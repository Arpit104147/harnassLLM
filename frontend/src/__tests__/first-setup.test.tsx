import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { HarnassClient, SetupStatus } from "../api/client";
import { FirstSetup } from "../features/setup/FirstSetup";
import { useFirstSetup } from "../features/setup/useFirstSetup";

const nothing: SetupStatus = {
  step: "", model: "", received: 0, size: 0, seconds_left: null, problem: "", model_id: "",
};
const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

describe("the first setup with one button", () => {
  const onStep = vi.fn();
  const onChoose = vi.fn();
  const onKey = vi.fn();
  /** A backend that says what `now` holds */
  const backend = (now: { status: SetupStatus }) => {
    const calls = {
      setupStatus: vi.fn(async () => now.status),
      startSetup: vi.fn(async () => (now.status = { ...nothing, step: "engine" as const })),
      stopSetup: vi.fn(async () => (now.status = nothing)),
    };
    return { calls, client: calls as unknown as HarnassClient };
  };
  function Page({ client, wanted = true }: { client: HarnassClient; wanted?: boolean }) {
    return <FirstSetup setup={useFirstSetup(client, wanted, onStep)} onChoose={onChoose} onKey={onKey} />;
  }
  const current = () => document.querySelector('[aria-current="step"]')!;
  beforeEach(() => void [onStep.mockClear(), onChoose.mockClear()]);

  it("gets the engine, then the model, and starts it", async () => {
    const now = { status: nothing };
    const { client, calls } = backend(now);
    render(<Page client={client} />);
    await wait(5_000);
    expect(calls.setupStatus).toHaveBeenCalledTimes(1); // it only looks again while something happens
    fireEvent.click(screen.getByRole("button", { name: "Set everything up" }));
    await wait(0);
    expect(current()).toHaveTextContent("The engine, which runs the modelLooking what fits");
    now.status = { ...nothing, step: "engine", received: 9_000_000, size: 27_000_000 };
    await wait(500);
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "33");
    expect(current()).toHaveTextContent("9 MB of 27 MB");
    now.status = {
      ...nothing, step: "model", model: "Qwen3VL 4B Q4_K_M", received: 1.2e9, size: 2.95e9, seconds_left: 240,
    };
    await wait(500);
    expect(current()).toHaveTextContent("The model: Qwen3VL 4B Q4_K_M1.2 GB of 3.0 GB, about 4 min left");
    expect(screen.getByRole("img", { name: "Done" })).toBeInTheDocument();
    now.status = { ...now.status, step: "loading", model_id: "qwen/4b" };
    await wait(500);
    expect(current()).toHaveTextContent("Starting the model");
    expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument();
    now.status = { ...now.status, step: "done" };
    await wait(500);
    expect(onStep.mock.calls.map(([status]) => status.step)).toEqual(["engine", "model", "loading", "done"]);
    expect(onStep).toHaveBeenLastCalledWith(expect.objectContaining({ model_id: "qwen/4b" }));
  });

  it("needs no download for somebody with an API key", async () => {
    const { client, calls } = backend({ status: nothing });
    render(<Page client={client} />);
    expect(screen.getByRole("region", { name: "A model on this computer" })).toHaveTextContent("about 3 GB");
    expect(screen.getByRole("region", { name: "An online service" })).toHaveTextContent("Nothing is downloaded");
    fireEvent.click(screen.getByRole("button", { name: "Use my API key" }));
    expect(onKey).toHaveBeenCalledOnce(); // the key is entered in the settings, and only there
    expect(calls.startSetup).not.toHaveBeenCalled();
  });

  it("says what did not work, and can be stopped or left out", async () => {
    const now = { status: nothing };
    const { client, calls } = backend(now);
    render(<Page client={client} />);
    fireEvent.click(screen.getByRole("button", { name: "Choose a model myself" }));
    expect(onChoose).toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Set everything up" }));
    await wait(0);
    now.status = { ...nothing, problem: "GitHub cannot be reached. Check the internet connection." };
    await wait(500);
    expect(screen.getByRole("alert")).toHaveTextContent("GitHub cannot be reached.");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await wait(0);
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    await wait(0);
    expect(calls.stopSetup).toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Set everything up" })).toBeInTheDocument();
    calls.startSetup.mockRejectedValueOnce(new Error("The server does not answer."));
    fireEvent.click(screen.getByRole("button", { name: "Set everything up" }));
    await wait(0);
    expect(screen.getByRole("alert")).toHaveTextContent("The server does not answer.");
  });

  it("goes on after the page was loaded again, and asks nothing when there is a model", async () => {
    const { client, calls } = backend({ status: { ...nothing, step: "model", model: "Small" } });
    const first = render(<Page client={client} wanted={false} />);
    await wait(2_000);
    expect(calls.setupStatus).not.toHaveBeenCalled();
    first.unmount();
    render(<Page client={client} />);
    await wait(0);
    expect(current()).toHaveTextContent("The model: Small");
  });
});
