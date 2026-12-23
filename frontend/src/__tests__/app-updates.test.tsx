import { act, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AppUpdate, HarnassClient } from "../api/client";
import { UpdateNotice } from "../features/updates/UpdateNotice";
import { UpdateSettings } from "../features/updates/UpdateSettings";
import { useAppUpdate } from "../features/updates/useAppUpdate";

const PAGE = "https://github.com/Arpit104147/harnassLLM/releases/tag/v0.5.0";
const newer: AppUpdate = { current: "0.4.0", latest: "0.5.0", newer: true, url: PAGE, problem: "" };
const same: AppUpdate = { current: "0.4.0", latest: "0.4.0", newer: false, url: "", problem: "" };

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

  it("is never asked for when the daily question is off", async () => {
    const { client, appUpdate } = clientWith(() => newer);
    render(<Notice client={client} daily={false} />);
    await wait(48 * 3_600_000);
    expect(appUpdate).not.toHaveBeenCalled();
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
