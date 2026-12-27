import { describe, expect, it } from "vitest";
import { type LoadedModelInfo, parseSseBuffer } from "../api/client";
import {
  chatLimit,
  contextOf,
  contextUse,
  currentEffort,
  findMatchingModel,
  formatContext,
  pickPreferredModel,
} from "../utils/models";

function model(id: string, extra: Partial<LoadedModelInfo> = {}): LoadedModelInfo {
  return { model_id: id, provider: "lmstudio", is_loaded: false, ...extra } as LoadedModelInfo;
}

describe("server events", () => {
  it("waits for the rest of an event that was cut in two", () => {
    const first = parseSseBuffer('event: content_delta\ndata: {"delta":"Hel');
    expect(first.events).toEqual([]);
    const second = parseSseBuffer(`${first.rest}lo"}\n\nevent: done\ndata: {}\n\n`);
    expect(second.rest).toBe("");
    expect(second.events).toEqual([
      { type: "content_delta", data: { delta: "Hello" } },
      { type: "done", data: {} },
    ]);
  });

  it("accepts Windows line ends and skips comments", () => {
    const raw = ': keepalive\r\n\r\nevent: thinking_delta\r\ndata: {"delta":"plan"}\r\n\r\n';
    expect(parseSseBuffer(raw)).toEqual({
      events: [{ type: "thinking_delta", data: { delta: "plan" } }],
      rest: "",
    });
  });
});

describe("finding a model", () => {
  it("knows the same model under the names of different servers", () => {
    const list = [
      model("google/gemma-4-26b-a4b-qat"),
      model("unsloth/inkling-2-mini:2", { is_loaded: true, context_length: 24576 }),
    ];
    expect(pickPreferredModel(list)?.model_id).toBe("unsloth/inkling-2-mini:2");
    for (const id of ["unsloth/inkling-2-mini", "unsloth/inkling-2-mini@0", "Inkling-2-Mini-GGUF:UD-Q4_K_XL"]) {
      expect(findMatchingModel(list, id)?.model_id).toBe("unsloth/inkling-2-mini:2");
    }
    expect(findMatchingModel(list, "unsloth/other")).toBeNull();
    expect(findMatchingModel(list, "")).toBeNull();
  });

  it("prefers the entry that reports its context size", () => {
    const list = [
      model("unsloth/Inkling-2-Mini-GGUF", { is_loaded: true }),
      model("Inkling-2-Mini-GGUF", { is_loaded: true, context_length: 150528 }),
    ];
    expect(findMatchingModel(list, "unsloth/inkling-2-mini")?.model_id).toBe("Inkling-2-Mini-GGUF");
  });
});

describe("effort", () => {
  const levels = (reasoning_levels: string[], default_reasoning_level: string) =>
    model("m", { reasoning_levels, default_reasoning_level });
  const onOff = levels(["off", "on"], "off");
  const named = levels(["low", "high", "max"], "high");

  it.each([
    [onOff, "", "fast", "off"],
    [onOff, "", "think", "on"],
    [onOff, "medium", "fast", "on"],
    [named, "", "fast", "high"],
    [named, "max", "think", "max"],
    [named, "off", "fast", "low"],
    [named, "medium", "think", "high"],
    [levels(["off", "low", "xhigh"], "low"), "max", "think", "xhigh"],
  ] as const)("uses a level the model has (%#)", (m, stored, mode, expected) => {
    expect(currentEffort(m, stored, mode)).toBe(expected);
  });
});

describe("context", () => {
  it("measures against whichever limit comes first", () => {
    const t = { hot_tokens_estimate: 2000 };
    expect(contextUse(t as never, 4000)).toEqual({ used: 2000, limit: 4000, percent: 50 });
    expect(contextUse(null, 4000)).toEqual({ used: 0, limit: 4000, percent: 0 });
  });

  it("shortens a chat at the person's limit, or before the model is full", () => {
    expect(chatLimit(100_000, 16_384)).toBe(12_288); // a quarter stays free for the answer
    expect(chatLimit(10_000, 16_384)).toBe(10_000);
    expect(chatLimit(10_000, 0)).toBe(10_000); // nobody says what the model can hold
  });

  it("knows what a model would hold before it is loaded", () => {
    expect(contextOf({ context_length: null, planned_context_length: 16_384 })).toBe(16_384);
    expect(contextOf({ context_length: 8192, planned_context_length: null })).toBe(8192);
    expect(contextOf(null)).toBe(0);
  });

  it("shortens sizes", () => {
    expect([16384, 24576, 150528, 200000, 512].map(formatContext)).toEqual([
      "16k", "24k", "147k", "200k", "512",
    ]);
  });
});
