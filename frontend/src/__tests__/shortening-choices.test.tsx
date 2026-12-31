import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { DetailsPanel } from "../features/details/DetailsPanel";
import { editable } from "../features/settings/draft";
import { LengthPage } from "../features/settings/LengthPage";
import { shorteningOf, shorteningSettings } from "../features/settings/shortening";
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
    expect(screen.getByRole("note")).toHaveTextContent("extra time and compute");
    unmount();
    const model = { service: "Sarvam", model_id: "cloud/sarvam/105b", context_length: 128_000 };
    const online = { models: [model], activeModelId: model.model_id, client: null } as unknown as Harness;
    render(<LengthPage draft={draft} saved={draft} set={vi.fn()} h={online} onEnginePage={vi.fn()} />);
    expect(screen.getByRole("note")).toHaveTextContent("extra tokens and API credits");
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
