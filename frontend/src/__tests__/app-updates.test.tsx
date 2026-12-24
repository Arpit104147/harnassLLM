import { act, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AppInstall, AppUpdate, HarnassClient } from "../api/client";
import { UpdateCover, UpdateNotice } from "../features/updates/UpdateNotice";
import { UpdateSettings } from "../features/updates/UpdateSettings";
import { useAppUpdate } from "../features/updates/useAppUpdate";

const PAGE = "https://github.com/Arpit104147/harnassLLM/releases/tag/v0.5.0";
const same: AppUpdate = {
  current: "0.4.0", latest: "0.4.0", newer: false, url: "", problem: "", can_install: false, just_installed: false,
};
const newer: AppUpdate = { ...same, latest: "0.5.0", newer: true, url: PAGE };

const clientWith = (answer: () => AppUpdate) => {
  const appUpdate = vi.fn(async (_again?: boolean) => answer());
  return { client: { appUpdate } as unknown as HarnassClient, appUpdate };
};
const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

function Notice({ client, daily = true }: { client: HarnassClient; daily?: boolean }) {
  return <UpdateNotice updates={useAppUpdate(client, daily)} />;
}

beforeEach(() => {
  vi.useFakeTimers();
  window.localStorage.clear();
});
afterEach(() => vi.useRealTimers());

describe("the line about a new version", () => {
  it("comes some seconds after the start, with a link to the download page", async () => {
    const { client, appUpdate } = clientWith(() => newer);
    render(<Notice client={client} />);
    expect(appUpdate).not.toHaveBeenCalled();
    await wait(5_000);
    expect(screen.getByText(/Version 0\.5\.0 is available/)).toBeInTheDocument();
    const link = screen.getByRole("link", { name: "See what's new" });
    expect(link).toHaveAttribute("href", PAGE);
    expect(link).toHaveAttribute("target", "_blank");
  });

  it("is waved away for this version only, also after a restart", async () => {
    let answer = newer;
    const { client } = clientWith(() => answer);
    const first = render(<Notice client={client} />);
    await wait(5_000);
    fireEvent.click(screen.getByRole("button", { name: "Not now" }));
    expect(screen.queryByText(/is available/)).not.toBeInTheDocument();
    first.unmount();
    render(<Notice client={client} />);
    await wait(5_000);
    expect(screen.queryByText(/is available/)).not.toBeInTheDocument();
    answer = { ...newer, latest: "0.6.0" };
    await wait(3_600_000);
    expect(screen.getByText(/Version 0\.6\.0 is available/)).toBeInTheDocument();
  });

  it("says nothing about an error, and nothing when there is no newer version", async () => {
    const failing = { appUpdate: vi.fn(async () => Promise.reject(new Error("no"))) } as unknown as HarnassClient;
    const first = render(<Notice client={failing} />);
    await wait(5_000);
    expect(first.container).toBeEmptyDOMElement();
    first.unmount();
    const { container } = render(<Notice client={clientWith(() => same).client} />);
    await wait(5_000);
    expect(container).toBeEmptyDOMElement();
  });

  it("does not come when the daily question is off", async () => {
    const { client, appUpdate } = clientWith(() => newer);
    const { container } = render(<Notice client={client} daily={false} />);
    await wait(48 * 3_600_000);
    expect(container).toBeEmptyDOMElement();
    expect(appUpdate).toHaveBeenCalledTimes(1); // for what the app knows by itself: whether it was just updated
  });

  it("says once that the app was updated, also when the daily question is off", async () => {
    const { client } = clientWith(() => ({ ...same, current: "0.5.0", latest: "0.5.0", url: PAGE, just_installed: true }));
    const { container } = render(<Notice client={client} daily={false} />);
    await wait(5_000);
    expect(screen.getByText(/This is version 0\.5\.0 now/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "See what's new" })).toHaveAttribute("href", PAGE);
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(container).toBeEmptyDOMElement();
  });
});

describe("updating with one click", () => {
  const nothing: AppInstall = {
    state: "", version: "", received: 0, size: 0, asks_password: true, problem: "", command: "",
  };
  const downloading: AppInstall = { ...nothing, state: "downloading", version: "0.5.0", size: 80_000_000 };
  const ready: AppInstall = { ...downloading, state: "ready", received: 80_000_000 };
  const installing: AppInstall = { ...ready, state: "installing" };
  const invoke = vi.fn(async (_command: string) => {});
  const beforeRestart = vi.fn();

  /** A backend that says what `now` holds, and moves on when it is told to. */
  const backend = (now: { install: AppInstall }) => {
    const calls = {
      appUpdate: vi.fn(async () => ({ ...newer, can_install: true })),
      appInstall: vi.fn(async () => now.install),
      downloadApp: vi.fn(async () => (now.install = { ...downloading, version: "", size: 0 })),
      installApp: vi.fn(async () => (now.install = installing)),
      cancelAppInstall: vi.fn(async () => (now.install = nothing)),
    };
    return { calls, client: calls as unknown as HarnassClient };
  };
  function App({ client, inTheWay = null }: { client: HarnassClient; inTheWay?: string | null }) {
    const updates = useAppUpdate(client, true, { inTheWay, beforeRestart });
    return (
      <>
        <UpdateNotice updates={updates} />
        <UpdateCover updates={updates} />
      </>
    );
  }
  const press = async (name: string) => {
    fireEvent.click(screen.getByRole("button", { name }));
    await wait(0);
  };

  beforeEach(() => {
    window.__TAURI_INTERNALS__ = { invoke };
    invoke.mockClear();
    beforeRestart.mockClear();
  });
  afterEach(() => delete window.__TAURI_INTERNALS__);

  it("downloads, installs and starts the app again", async () => {
    const now = { install: nothing };
    const { client, calls } = backend(now);
    render(<App client={client} />);
    await wait(5_000);
    await press("Update now");
    expect(screen.getByText("Starting the download")).toBeInTheDocument();
    now.install = { ...downloading, received: 20_000_000 };
    await wait(500);
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "25");
    expect(screen.getByText("20 MB of 80 MB")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Not now" })).not.toBeInTheDocument();
    now.install = ready;
    await wait(500);
    expect(calls.installApp).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("dialog", { name: "Update" })).toHaveTextContent(
      "Installing version 0.5.0Type your password in the window that opens.",
    );
    now.install = { ...installing, state: "installed" };
    await wait(500);
    expect(screen.getByRole("dialog")).toHaveTextContent("Version 0.5.0 is installed");
    expect(beforeRestart).toHaveBeenCalledTimes(1); // the window needs a moment to write this down
    expect(invoke).not.toHaveBeenCalled();
    await wait(700);
    await vi.waitFor(() => expect(invoke.mock.calls.map(([command]) => command)).toEqual(["restart_app"]));
  });

  it("waits with the restart while something would be lost", async () => {
    const now = { install: nothing };
    const { client, calls } = backend(now);
    const { rerender } = render(<App client={client} inTheWay="An answer is still being written." />);
    await wait(5_000);
    await press("Update now");
    now.install = ready;
    await wait(500);
    expect(screen.getByText(/Version 0\.5\.0 is ready/)).toBeInTheDocument();
    expect(screen.getByText(/An answer is still being written\./)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Install and restart" })).toBeDisabled();
    rerender(<App client={client} />);
    await wait(60_000);
    expect(calls.installApp).not.toHaveBeenCalled(); // never as a surprise later on
    await press("Install and restart");
    expect(calls.installApp).toHaveBeenCalledTimes(1);
  });

  it("says what did not work, and lets the user try again", async () => {
    const now = { install: nothing };
    const { client, calls } = backend(now);
    render(<App client={client} />);
    await wait(5_000);
    await press("Update now");
    now.install = { ...nothing, problem: "The download was interrupted. Try again." };
    await wait(500);
    expect(screen.getByRole("alert")).toHaveTextContent("The download was interrupted.");
    await press("Try again");
    now.install = ready;
    await wait(500);
    now.install = { ...ready, problem: "This system has no window for the password.", command: "sudo apt install ./new.deb" };
    await wait(500);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("no window for the password");
    expect(screen.getByText("sudo apt install ./new.deb")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Copy the command" })).toBeInTheDocument();
    calls.installApp.mockRejectedValueOnce(new Error("An answer is still being written."));
    await press("Install and restart");
    expect(screen.getByRole("alert")).toHaveTextContent("An answer is still being written.");
    expect(screen.getByRole("button", { name: "Install and restart" })).toBeEnabled();
  });

  it("can be stopped while it downloads", async () => {
    const { client, calls } = backend({ install: nothing });
    render(<App client={client} />);
    await wait(5_000);
    await press("Update now");
    await press("Cancel");
    expect(calls.cancelAppInstall).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "Update now" })).toBeInTheDocument();
  });

  it("asks for a restart by hand where the app cannot do it", async () => {
    invoke.mockRejectedValueOnce(new Error("no such command"));
    const now = { install: nothing };
    render(<App client={backend(now).client} />);
    await wait(5_000);
    await press("Update now");
    now.install = { ...ready, state: "installed" };
    await wait(500);
    await wait(700);
    await vi.waitFor(async () => {
      await wait(0);
      expect(screen.getByRole("dialog")).toHaveTextContent("Please close the app and open it again.");
    });
  });

  it("is not offered by a copy that cannot install anything", async () => {
    const { client } = clientWith(() => newer);
    render(<Notice client={client} />);
    await wait(5_000);
    expect(screen.queryByRole("button", { name: "Update now" })).not.toBeInTheDocument();
  });
});

describe("the settings part", () => {
  function Settings({ client, onDaily = () => {} }: { client: HarnassClient; onDaily?: (on: boolean) => void }) {
    const [daily, setDaily] = useState(true);
    const updates = useAppUpdate(client, false);
    return <UpdateSettings updates={updates} daily={daily} onDaily={(on) => (setDaily(on), onDaily(on))} />;
  }
  const look = async () => {
    fireEvent.click(screen.getByRole("button", { name: "Look for a new version" }));
    await wait(0);
  };

  it("shows this version and looks when told", async () => {
    let answer = same;
    const { client, appUpdate } = clientWith(() => answer);
    render(<Settings client={client} />);
    await wait(0);
    expect(screen.getByText("This is version 0.4.0.")).toBeInTheDocument();
    await look();
    expect(appUpdate).toHaveBeenLastCalledWith(true);
    expect(screen.getByText("You have the newest version.")).toBeInTheDocument();
    answer = newer;
    await look();
    expect(screen.getByText(/Version 0\.5\.0 is available\./)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "See what's new" })).toHaveAttribute("href", PAGE);
    answer = { ...same, problem: "GitHub could not be reached." };
    await look();
    expect(screen.getByText("GitHub could not be reached.")).toBeInTheDocument();
  });

  it("has a switch for the daily question", () => {
    const onDaily = vi.fn();
    render(<Settings client={clientWith(() => same).client} onDaily={onDaily} />);
    const daily = screen.getByRole("switch", { name: "Look for new versions once a day" });
    expect(daily).toBeChecked();
    fireEvent.click(daily);
    expect(onDaily).toHaveBeenCalledWith(false);
    expect(daily).not.toBeChecked();
  });
});

describe("the hook", () => {
  it("shares what the button found with the sidebar", async () => {
    const { client } = clientWith(() => newer);
    const { result } = renderHook(() => useAppUpdate(client, true));
    await act(() => result.current.check());
    expect(result.current.notice?.latest).toBe("0.5.0");
  });
});
