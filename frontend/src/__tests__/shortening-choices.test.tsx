import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { DetailsPanel } from "../features/details/DetailsPanel";
import { editable } from "../features/settings/draft";
import { LengthPage } from "../features/settings/LengthPage";
import { Conversation, type ConversationActions } from "../features/conversation/Conversation";
import { shorteningOf, shorteningOfChat, shorteningSettings } from "../features/settings/shortening";
import { applyTurnEvent, newTurn, withAnswer } from "../state/liveTurn";
import type { TimelineEntry } from "../state/timeline";
import type { Harness } from "../state/useHarness";

const SETTINGS = {
  lmstudio_url: "http://localhost:1234",
  unsloth_url: "http://127.0.0.1:8888",
  custom_url: "http://127.0.0.1:8080",
  soft_token_cap: 10_000,
  rollover_floor_tokens: 2_800,
  max_output_tokens: 3_072,
  max_steps_per_turn: 60,
  max_skills: 5,
  rollover_mode: "auto",
  auto_rollover_strategy: "archive",
  terminal_mode: "advanced",
  check_app_updates: true,
};

describe("the five choices for a long chat", () => {
  it("reads the two settings of the backend as one choice, and old values as before", () => {
    expect(shorteningOf("auto", undefined)).toBe("archive");
    expect(shorteningOf("auto", "fast_compress")).toBe("fast_compress");
    expect(shorteningOf("auto", "smart_compress")).toBe("smart_compress");
    expect(shorteningOf("ask", "smart_compress")).toBe("ask");
    expect(shorteningOf("off", "")).toBe("off");
    expect(shorteningSettings("off")).toEqual({ rollover_mode: "off" });
    expect(shorteningSettings("fast_compress")).toEqual({ rollover_mode: "auto", auto_rollover_strategy: "fast_compress" });
  });

  it("warns what Smart compress costs, for a model on this computer and for an online one", () => {
    const draft = editable({ ...SETTINGS, auto_rollover_strategy: "smart_compress" } as never);
    const local = { models: [], activeModelId: "", client: null } as unknown as Harness;
    const { unmount } = render(<LengthPage draft={draft} saved={draft} set={vi.fn()} h={local} onEnginePage={vi.fn()} />);
    expect(screen.getByRole("combobox", { name: "When a chat gets long" })).toHaveTextContent("Automatically smart compress");
    // The setting is for every chat, so both prices are named whatever model is chosen now
    expect(screen.getByRole("note")).toHaveTextContent("extra time and compute");
    expect(screen.getByRole("note")).toHaveTextContent("extra tokens and API credits");
    unmount();
    const model = { service: "Sarvam", model_id: "cloud/sarvam/105b", context_length: 128_000 };
    const online = { models: [model], activeModelId: model.model_id, client: null } as unknown as Harness;
    render(<LengthPage draft={draft} saved={draft} set={vi.fn()} h={online} onEnginePage={vi.fn()} />);
    expect(screen.getByRole("note")).toHaveTextContent("extra tokens and API credits");
    expect(screen.getByRole("note")).toHaveTextContent("extra time and compute");
  });

  it("does not take a way that was left in the settings beside Do nothing for a choice", () => {
    const settings = { rollover_mode: "off", auto_rollover_strategy: "smart_compress" } as const;
    expect(shorteningOfChat({ rollover_mode: "auto", auto_rollover_strategy: "" }, settings)).toBe("archive");
    expect(shorteningOfChat({ rollover_mode: "auto", auto_rollover_strategy: "smart_compress" }, settings)).toBe("smart_compress");
    expect(shorteningOfChat({ rollover_mode: "auto", auto_rollover_strategy: "" }, { ...settings, rollover_mode: "auto" })).toBe("smart_compress");
    expect(shorteningOfChat(null, settings)).toBe("off");
  });

  it("offers the three ways on the reminder, as soon as the answer is done", () => {
    const question: TimelineEntry = { kind: "user", id: "u", text: "Write the shop", attachments: [] } as unknown as TimelineEntry;
    const outcome = { triggered: false, kind: "suggested", before_tokens: 7_000, after_tokens: 7_000 };
    const turn = applyTurnEvent(newTurn(new AbortController(), [question], 0), { type: "rollover", data: outcome } as never, 1);
    const shorten = vi.fn();
    const show = (timeline: TimelineEntry[], live: typeof turn | null) => (
      <Conversation timeline={timeline} live={live} project="/p" canRewrite={false} actions={{ shorten } as unknown as ConversationActions} empty={null} />
    );
    const { rerender } = render(show(turn.timeline, turn));
    const names = ["Archive", "Fast compress", "Smart compress"];
    for (const name of names) expect(screen.getByRole("button", { name })).toBeDisabled();
    const done = withAnswer(turn, { error: "The chat no longer fits into what the model can hold." });
    rerender(show(done, null));
    for (const name of names) fireEvent.click(screen.getByRole("button", { name }));
    expect(shorten.mock.calls).toEqual([["archive"], ["fast-compress"], ["compress"]]);
    expect(screen.getByRole("button", { name: "Smart compress" })).toHaveAttribute("title", expect.stringContaining("tokens and credits"));
    // A reminder with nothing below it is shown as well, and one of an older message is not
    expect(withAnswer(turn)).toHaveLength(2);
    rerender(show([...done, { ...question, id: "u2" } as TimelineEntry], null));
    expect(screen.queryByRole("button", { name: "Archive" })).toBeNull();
  });

  it("says what came instead when the model wrote no summary", () => {
    const turn = newTurn(new AbortController(), [], 0);
    const said = (kind: string) =>
      applyTurnEvent(turn, { type: "rollover", data: { triggered: true, kind, fallback_note: "busy", before_tokens: 9, after_tokens: 3 } } as never, 1)
        .answer.notices[0];
    expect(said("fast_compress")).toContain("the app wrote a short summary itself (9 to 3 tokens)");
    expect(said("rollover")).toContain("only archived");
  });

  it("lets an open chat choose its own, and shows the settings for an old chat", () => {
    const updateSession = vi.fn();
    const h = {
      mode: "chat", activeSession: { id: "s1", rollover_mode: "auto", auto_rollover_strategy: "" },
      settings: { soft_token_cap: 10_000, rollover_mode: "auto", auto_rollover_strategy: "fast_compress" },
      telemetry: null, live: null, model: { service: "Sarvam" }, longFrom: 10_000, refreshInspector: vi.fn(), updateSession,
    } as unknown as Harness;
    render(<DetailsPanel h={h} tab="context" onSelectTab={vi.fn()} onClose={vi.fn()} />);
    const menu = screen.getByRole("combobox", { name: "When a chat gets long" }) as HTMLSelectElement;
    expect(menu.value).toBe("fast_compress");
    expect([...menu.options].map((o) => o.value)).toEqual(["archive", "fast_compress", "smart_compress", "ask", "off"]);
    fireEvent.change(menu, { target: { value: "smart_compress" } });
    expect(updateSession).toHaveBeenCalledWith({ rollover_mode: "auto", auto_rollover_strategy: "smart_compress" });
    fireEvent.change(menu, { target: { value: "off" } });
    expect(updateSession).toHaveBeenLastCalledWith({ rollover_mode: "off" });
  });
});
