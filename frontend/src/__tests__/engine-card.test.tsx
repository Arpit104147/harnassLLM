import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { EngineCard, useCanStepIn } from "../features/sidebar/EngineCard";
import type { Harness } from "../state/useHarness";

/** Like in the app, which also offers it on the empty start page */
function Card({ h }: { h: Harness }) {
  const canStepIn = useCanStepIn(h);
  return (
    <EngineCard h={h} overview={null} showBuiltIn={false} canStepIn={canStepIn} onSetUp={() => {}} onEngineChanged={() => {}} />
  );
}

function setup(engines: { problem: string }[], modelsError: string | null = "LM Studio is not running") {
  const h = {
    provider: "lmstudio",
    modelsError,
    models: [],
    model: null,
    loadingModelId: null,
    client: { listEngines: vi.fn(async () => ({ engines, active: "" })) },
    useOwnEngine: vi.fn(async () => {}),
    setBanner: vi.fn(),
  } as unknown as Harness;
  render(<Card h={h} />);
  return h;
}

describe("what a service on the internet costs", () => {
  const spent = (INR: number) => ({ costs: INR ? { INR } : {}, read_tokens: 0, cached_tokens: 0, written_tokens: 0, unpriced: false });
  const show = (today: number, month: number, price: unknown = { currency: "INR", read: 14, write: 55 }) => {
    const model = { model_id: "cloud/sarvam/m", display_name: "DeepSeek", service: "Sarvam", price };
    const h = { provider: "openai_compat", modelsError: null, models: [model], model, spending: { chat: spent(0), today: spent(today), month: spent(month) } };
    render(<Card h={h as unknown as Harness} />);
    return document.querySelector(".cost-words")?.textContent;
  };

  it("stands below the model, also before the first question", () => {
    expect(show(1.654, 12.4)).toBe("Today ₹1.65This month ₹12.40");
    cleanup();
    expect(show(0, 0)).toBe("Today ₹0This month ₹0");
    cleanup();
    expect(show(0, 0, null)).toBeUndefined(); // the service does not say its prices
  });
});

describe("a model server that is not running", () => {
  it("offers the app's own engine, and switches only on a click", async () => {
    const h = setup([{ problem: "" }]);
    const own = await screen.findByRole("button", { name: "Use the app's own engine" });
    expect(screen.getByText(/For this chat and new ones/)).toBeInTheDocument();
    expect(h.useOwnEngine).not.toHaveBeenCalled();
    fireEvent.click(own);
    expect(h.useOwnEngine).toHaveBeenCalledOnce();
  });

  it("offers nothing when no engine of the app's own works", async () => {
    const h = setup([{ problem: "does not start" }]);
    await vi.waitFor(() => expect(h.client?.listEngines).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: "Use the app's own engine" })).toBeNull();
  });
});
