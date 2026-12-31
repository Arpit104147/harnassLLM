import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { HarnassClient, type SessionAnalytics } from "../api/client";
import { DetailsPanel } from "../features/details/DetailsPanel";
import type { Harness } from "../state/useHarness";

type Figure = SessionAnalytics["input_tokens"];
const figure = (value: number | null, source: Figure["source"] = "counted", note = ""): Figure => ({ value, source, note });
const nobodyKnows = figure(null, "unknown");
const noCost = { amounts: {}, source: "unknown", note: "", service_requests: 0, estimated_requests: 0, free_requests: 0 } as const;

/** What the server says about a chat with a model on this computer, whose server did not say what it still knew */
function numbers(more: Partial<SessionAnalytics> = {}): SessionAnalytics {
  return {
    schema_version: "harnassllm-analytics-1", session_id: "s_1", title: "", provider: "lmstudio", model_id: "m",
    models_used: ["m"], service_models: [], task_sha256: "", started_at: "", ended_at: "",
    reasoning: { mode: "", level: "", preserve_thinking: false, effort: "", efforts: [] },
    input_tokens: figure(12_300, "mixed"), output_tokens: figure(900, "provider"), cached_input_tokens: nobodyKnows,
    new_input_tokens: nobodyKnows, reasoning_tokens: nobodyKnows, cache_hit_rate: nobodyKnows,
    api_requests: figure(4), tool_calls: figure(3), failed_tool_calls: figure(0), model_time_ms: figure(65_000, "measured"),
    wall_time_ms: figure(3_720_000, "measured"), context_compressions: figure(0), repair_requests: figure(0), review_requests: figure(0),
    tests: { final: "not_run", runs: {}, source: "counted", note: "" },
    files: { created: [], modified: [], missing: [], lines: nobodyKnows, bytes: nobodyKnows },
    cost: { ...noCost, source: "not_applicable", note: "The model runs on this computer." },
    compressions: {
      events: [], by_kind: {}, automatic: 0, manual: 0, trigger_unknown: 0, tokens_before: nobodyKnows, tokens_after: nobodyKnows,
      summary_requests: figure(0), summary_input_tokens: nobodyKnows, summary_output_tokens: nobodyKnows, summary_time_ms: nobodyKnows,
    },
    correction_rounds: figure(0), most_correction_rounds: figure(0),
    verification: { passed: 0, failed: 0, skipped: 0, unavailable: 0, unverified: 0, source: "unknown", note: "No check was recorded." },
    ram_peak_mb: nobodyKnows, ram_average_mb: nobodyKnows, agents: [], paid_equivalent: noCost, notes: [],
    ...more,
  };
}

function harness(client: object, more: object = {}) {
  return {
    mode: "code",
    activeSession: { id: "s_1", rollover_mode: "auto" },
    settings: { rollover_mode: "auto", soft_token_cap: 100_000 },
    telemetry: null,
    modelContext: 16_384,
    longFrom: 12_288,
    live: null,
    notes: null,
    projectPrompts: null,
    spending: null,
    refreshInspector: vi.fn(),
    client,
    ...more,
  } as unknown as Harness;
}

const panel = (h: Harness, tab: "usage" | "context" = "usage") => (
  <DetailsPanel h={h} tab={tab} onSelectTab={vi.fn()} onClose={vi.fn()} />
);
/** The row of a number, as somebody reads it */
const row = (label: string) => screen.getByText(label).closest(".fact")?.textContent?.trim();

beforeEach(() => window.localStorage.clear());

describe("The usage of a chat", () => {
  it("says for each number where it comes from, and never shows an unknown one as 0", async () => {
    render(panel(harness({ usage: vi.fn().mockResolvedValue(numbers()) })));
    await screen.findByText("Read");
    expect(row("Read")).toBe("Read12,300 tokens partly estimated");
    expect(row("Written")).toBe("Written900 tokens reported");
    expect(row("Requests to the model")).toBe("Requests to the model4 counted");
    expect(row("Of them, failed or not allowed")).toBe("Of them, failed or not allowed0 counted");
    expect(row("Time of the model")).toBe("Time of the model1 min 5 s measured");
    expect(row("First to last message")).toBe("First to last message1 h 2 min measured");
    for (const label of ["Of it, new", "Of it, from the cache", "Cache hit rate", "Of it, thinking", "At most", "On average"]) {
      expect(row(label)).toBe(`${label}Unknown`);
    }
    expect(row("Paid")).toBe("PaidNothing, the model runs on this computer");
    expect(row("Test runs")).toBe("Test runsNone recorded");
    expect(screen.getByText("This chat was never shortened.")).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Agents" })).toBeNull();
  });

  it("keeps what was paid, what was free and what it would have cost apart", async () => {
    const cost = {
      amounts: { USD: 0.42 }, source: "provider", note: "Without taxes.", service_requests: 10, estimated_requests: 0, free_requests: 3,
    } as const;
    const equivalent = { ...noCost, amounts: { USD: 1.5 }, source: "estimated", note: "Never charged." } as const;
    const usage = vi.fn(async (_id: string, price: object | null) =>
      numbers({ provider: "openai_compat", cost, paid_equivalent: price ? equivalent : noCost }));
    render(panel(harness({ usage })));
    await screen.findByText("Paid");
    // The app works a cost out itself, so it does not call it reported
    expect(row("Paid")).toBe("Paid$0.42 countedWithout taxes.");
    expect(row("Requests that cost nothing")).toBe("Requests that cost nothing3 of 10 counted");
    expect(row("Would have cost")).toContain("No price to compare with");

    fireEvent.click(screen.getByRole("button", { name: "Set a price" }));
    fireEvent.change(screen.getByLabelText("Reading"), { target: { value: "0.3" } });
    fireEvent.change(screen.getByLabelText("Writing"), { target: { value: "1.2" } });
    fireEvent.submit(screen.getByRole("form", { name: "Price of a paid model" }));
    await waitFor(() => expect(row("Would have cost")).toBe("Would have cost$1.50 Change the price estimated"));
    const price = { read: 0.3, write: 1.2, cached: null, currency: "USD" };
    expect(usage).toHaveBeenLastCalledWith("s_1", price);
    expect(row("Paid")).toContain("$0.42");
    // The next chat is compared with the same price
    expect(JSON.parse(window.localStorage.getItem("harnass_paid_price") ?? "")).toEqual(price);
    fireEvent.click(screen.getByRole("button", { name: "Change the price" }));
    fireEvent.click(screen.getByRole("button", { name: "Remove the price" }));
    await waitFor(() => expect(row("Would have cost")).toContain("No price to compare with"));
    expect(window.localStorage.getItem("harnass_paid_price")).toBeNull();
  });

  it("shows a free model as 0 and a price nobody publishes as unknown", async () => {
    const cost = { amounts: { USD: 0 }, source: "provider", note: "", service_requests: 2, estimated_requests: 0, free_requests: 2 } as const;
    const { unmount } = render(panel(harness({ usage: vi.fn().mockResolvedValue(numbers({ cost })) })));
    await screen.findByText("Paid");
    expect(row("Paid")).toBe("Paid$0 counted");
    unmount();
    const hidden = { ...noCost, note: "The service does not publish its prices.", service_requests: 2 };
    render(panel(harness({ usage: vi.fn().mockResolvedValue(numbers({ cost: hidden })) })));
    await screen.findByText("Paid");
    expect(row("Paid")).toBe("PaidUnknown The service does not publish its prices.");
  });

  it("lists shortenings with their size, checks, repairs and the agents by role", async () => {
    const event = { kind: "smart_compress", tokens_before: 9_000, tokens_after: 3_000, automatic: true, chunk: "", at: "" };
    const events = [{ ...event, kind: "unknown", tokens_before: null, tokens_after: null, automatic: null }, ...Array(6).fill(event)];
    const base = numbers();
    const usage = vi.fn().mockResolvedValue(
      numbers({
        compressions: {
          ...base.compressions, events, summary_requests: figure(6), summary_input_tokens: figure(4_000, "provider"),
          summary_output_tokens: figure(500, "provider"), summary_time_ms: figure(30_000, "measured"),
        },
        correction_rounds: figure(3), most_correction_rounds: figure(2),
        verification: { passed: 2, failed: 1, skipped: 1, unavailable: 0, unverified: 0, source: "counted", note: "" },
        agents: [{
          role: "developer", requests: 5, input_tokens: 8_000, cached_input_tokens: 6_000, output_tokens: 700, cost: { USD: 0.05 }, source: "provider",
        }],
      }),
    );
    render(panel(harness({ usage })));
    const part = within(await screen.findByRole("region", { name: "Shortenings" }));
    expect(part.getAllByText("Smart compress")).toHaveLength(5);
    expect(part.getAllByRole("listitem")[0].textContent).toBe("Smart compress by itself9,000 to 3,000 tokens estimated");
    fireEvent.click(part.getByRole("button", { name: "Show all 7 shortenings" }));
    expect(part.getAllByRole("listitem")[6].textContent).toBe("Unknown kind Size unknown");
    expect(row("Read for them")).toBe("Read for them4,000 tokens reported");
    expect([row("Passed"), row("Failed"), row("Skipped")]).toEqual(["Passed2 counted", "Failed1 counted", "Skipped1 counted"]);
    expect(row("Repairs by the model")).toBe("Repairs by the model3 counted");
    expect(row("Most in one task")).toBe("Most in one task2 counted");
    const agents = within(screen.getByRole("region", { name: "Agents" }));
    expect(agents.getByText("Developer")).toBeTruthy();
    expect(agents.getByText("Read").closest(".fact")?.textContent).toBe("Read8,000 tokens, 6,000 from the cache reported");
    expect(agents.getByText("$0.05")).toBeTruthy();
  });

  it("explains the numbers when somebody asks", async () => {
    const usage = vi.fn().mockResolvedValue(
      numbers({ input_tokens: figure(10, "mixed", "1 of 2 answers as the server said."), notes: ["A branch of another chat."] }),
    );
    render(panel(harness({ usage })));
    await screen.findByText("Read");
    expect(screen.queryByText("1 of 2 answers as the server said.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Where do the numbers come from?" }));
    expect(screen.getByText("1 of 2 answers as the server said.")).toBeTruthy();
    expect(screen.getByText("A branch of another chat.")).toBeTruthy();
  });

  it("is read only while it is open, and again when an answer has ended", async () => {
    vi.useFakeTimers();
    const usage = vi.fn().mockResolvedValue(numbers());
    const client = { usage };
    const { rerender } = render(panel(harness(client), "context"));
    expect(usage).not.toHaveBeenCalled();
    rerender(panel(harness(client)));
    await act(async () => {});
    expect(usage).toHaveBeenCalledTimes(1);
    rerender(panel(harness(client, { live: { answer: { parts: [] } } })));
    await act(async () => vi.advanceTimersByTime(600_000));
    expect(usage).toHaveBeenCalledTimes(1); // no polling, and nothing new before the answer has ended
    usage.mockResolvedValue(numbers({ tool_calls: figure(8) }));
    rerender(panel(harness(client)));
    await act(async () => {});
    expect(usage).toHaveBeenCalledTimes(2);
    expect(row("Tool calls")).toBe("Tool calls8 counted");
    // Another chat never shows the numbers of this one
    let late = (_found: SessionAnalytics) => {};
    usage.mockReturnValue(new Promise<SessionAnalytics>((done) => (late = done)));
    rerender(panel(harness(client, { activeSession: { id: "s_2", rollover_mode: "auto" } })));
    expect(screen.queryByText("Tool calls")).toBeNull();
    rerender(panel(harness(client, { activeSession: null })));
    await act(async () => late(numbers()));
    expect(screen.queryByText("Tool calls")).toBeNull();
    vi.useRealTimers();
  });

  it("says that an empty chat has no numbers yet, and when they could not be read", async () => {
    const usage = vi.fn().mockResolvedValue(numbers({ api_requests: figure(0) }));
    const { unmount } = render(panel(harness({ usage })));
    expect(await screen.findByText("What this chat uses and costs shows here after the first answer.")).toBeTruthy();
    expect(screen.queryByText("Paid")).toBeNull();
    unmount();
    render(panel(harness({ usage: vi.fn().mockRejectedValue(new Error("down")) })));
    expect(await screen.findByText("The usage could not be read. Try again.")).toBeTruthy();
  });
});

describe("Saving the usage", () => {
  afterEach(() => vi.restoreAllMocks());

  it("saves what the chat used as JSON or CSV", async () => {
    const made = vi.fn((_blob: Blob) => "blob:usage");
    Object.assign(URL, { createObjectURL: made, revokeObjectURL: vi.fn() });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const usageExport = vi.fn().mockResolvedValue("metric,value,source,note\n");
    render(panel(harness({ usageExport, usage: vi.fn().mockResolvedValue(numbers()) })));

    fireEvent.click(screen.getByRole("button", { name: "Save as CSV" }));
    await waitFor(() => expect(click).toHaveBeenCalled());
    expect(usageExport).toHaveBeenCalledWith("s_1", "csv", null);
    expect(made.mock.calls[0][0].type).toBe("text/csv;charset=utf-8");

    fireEvent.click(screen.getByRole("button", { name: "Save as JSON" }));
    await waitFor(() => expect(usageExport).toHaveBeenLastCalledWith("s_1", "json", null));
  });

  it("says when it did not work, and waits for a chat", async () => {
    const usage = vi.fn().mockResolvedValue(numbers());
    const { unmount } = render(panel(harness({ usage, usageExport: vi.fn().mockRejectedValue(new Error("down")) })));
    fireEvent.click(screen.getByRole("button", { name: "Save as JSON" }));
    expect(await screen.findByText("The usage could not be saved. Try again.")).toBeTruthy();
    unmount();

    render(panel(harness({ usage }, { activeSession: null })));
    expect(screen.getByRole("button", { name: "Save as JSON" })).toHaveProperty("disabled", true);
  });

  it("asks the server with the price, and leaves out what was not typed", async () => {
    const asked = vi.fn(async (_url: string | URL | Request, _init?: RequestInit) => new Response("{}", { headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", asked);
    const client = new HarnassClient({ url: "http://127.0.0.1:1", token: "t" });
    await client.usage("s_1", { read: 0.3, write: 1.2, cached: null, currency: "EUR" });
    await client.usageExport("s_1", "csv");
    expect(asked.mock.calls.map(([url]) => String(url).split("/sessions/")[1])).toEqual([
      "s_1/analytics?format=json&paid_read=0.3&paid_write=1.2&paid_currency=EUR",
      "s_1/analytics?format=csv",
    ]);
    vi.unstubAllGlobals();
  });
});
