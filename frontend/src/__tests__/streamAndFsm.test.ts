import { describe, expect, it } from "vitest";
import type { LoadedModelInfo } from "../api/client";
import { parseSseBuffer } from "../api/client";
import {
  findMatchingModel,
  pickPreferredModel,
  stripModelInstanceSuffix,
} from "../utils/modelMeta";
import {
  canSubmitPrompt,
  chatFsmReducer,
  initialChatFsmState,
  isTurnActive,
} from "../state/chatFsm";
import {
  classifyDiffLines,
  isNearScrollBottom,
  parseMarkdownBlocks,
} from "../utils/streamBlocks";

describe("parseSseBuffer", () => {
  it("parses chunked SSE frames split across reads", () => {
    const chunk1 = 'event: content_delta\ndata: {"delta":"Hel';
    const r1 = parseSseBuffer(chunk1);
    expect(r1.events).toHaveLength(0);
    expect(r1.rest).toBe(chunk1);

    const chunk2 = 'lo"}\n\nevent: done\ndata: {"stop_reason":"end_turn"}\n\n';
    const r2 = parseSseBuffer(r1.rest + chunk2);
    expect(r2.rest).toBe("");
    expect(r2.events).toHaveLength(2);
    expect(r2.events[0]).toEqual({
      type: "content_delta",
      data: { delta: "Hello" },
    });
    expect(r2.events[1]).toEqual({
      type: "done",
      data: { stop_reason: "end_turn" },
    });
  });

  it("supports CRLF framing delimiters", () => {
    const raw = 'event: thinking_delta\r\ndata: {"delta":"plan"}\r\n\r\n';
    const res = parseSseBuffer(raw);
    expect(res.rest).toBe("");
    expect(res.events).toEqual([
      { type: "thinking_delta", data: { delta: "plan" } },
    ]);
  });

  it("ignores SSE keepalive comment frames cleanly", () => {
    const raw = ': keepalive\n\n: keepalive\n\nevent: content_delta\ndata: {"delta":"ok"}\n\n';
    const res = parseSseBuffer(raw);
    expect(res.rest).toBe("");
    expect(res.events).toEqual([
      { type: "content_delta", data: { delta: "ok" } },
    ]);
  });
});

describe("streamBlocks utilities", () => {
  it("splits markdown blocks including open code fences mid-stream", () => {
    const blocks = parseMarkdownBlocks(
      "# Summary\n\nParagraph text.\n\n- item one\n- item two\n\n```python\ndef hi():",
    );
    expect(blocks.map((b) => b.kind)).toEqual([
      "heading",
      "paragraph",
      "list",
      "code",
    ]);
    expect(blocks[0].level).toBe(1);
    expect(blocks[3].lang).toBe("python");
    expect(blocks[3].content).toBe("def hi():");
  });

  it.each([
    ["c# label", "```c#\nint x = 1;\n```", "c#", "int x = 1;"],
    ["label with attributes", '```python title="app.py"\nx = 1\n```', "python", "x = 1"],
    ["space before the label", "``` python\nx = 1\n```", "python", "x = 1"],
    ["file path label", "```src/app.py\nx = 1\n```", "src/app.py", "x = 1"],
    ["four backticks around three", "````md\n```js\n1\n```\n````", "md", "```js\n1\n```"],
    ["fence indented under a list", "1. Run:\n   ```sh\n   ls\n     -a\n   ```", "sh", "ls\n  -a"],
    ["fence on a list marker line", "- ```sh\n  ls\n  ```", "sh", "ls"],
    ["indented backticks inside the code", "```py\n    ```\n    x\n```", "py", "    ```\n    x"],
  ])("parses a code block with %s and the text after it", (_name, md, lang, content) => {
    const blocks = parseMarkdownBlocks(`${md}\n\nAfter.`);
    const code = blocks.find((b) => b.kind === "code");
    expect(code).toMatchObject({ lang, content });
    expect(blocks[blocks.length - 1]).toMatchObject({ kind: "paragraph", content: "After." });
  });

  it("keeps a one-line triple-backtick snippet as text", () => {
    expect(parseMarkdownBlocks("Run:\n```pip install x```\nDone.")).toMatchObject([
      { kind: "paragraph", content: "Run:\n```pip install x```\nDone." },
    ]);
  });

  it("waits for heading text while a heading is still streaming", () => {
    expect(parseMarkdownBlocks("Intro\n\n## ").map((b) => b.kind)).toEqual(["paragraph"]);
    expect(parseMarkdownBlocks("Intro\n\n## Next").map((b) => b.kind)).toEqual([
      "paragraph",
      "heading",
    ]);
  });

  it("always finishes, whatever order the lines come in", () => {
    const parts = [
      "", "  ", "text", "#", "# ", "## T", "#### deep", "#tag", "```", "```c#", "``` py x",
      "```a```", "````md", "~~~", "  ```", "- item", "- ", "- ```sh", "-", "1. one", "`", "> q",
    ];
    for (const a of parts) {
      for (const b of parts) {
        for (const c of parts) {
          const text = [a, b, c].join("\n");
          expect(parseMarkdownBlocks(text).length).toBeLessThanOrEqual(3);
        }
      }
    }
  });

  it("classifies unified diff lines deterministically", () => {
    const lines = classifyDiffLines(
      "--- a/main.py\n+++ b/main.py\n@@ -1,2 +1,2 @@\n-old\n+new\n ctx",
    );
    expect(lines.map((l) => l.kind)).toEqual([
      "meta",
      "meta",
      "hunk",
      "del",
      "add",
      "ctx",
    ]);
  });

  it("checks sticky scroll threshold accurately", () => {
    expect(
      isNearScrollBottom({ scrollHeight: 1000, scrollTop: 480, clientHeight: 500 }),
    ).toBe(true);
    expect(
      isNearScrollBottom({ scrollHeight: 1000, scrollTop: 300, clientHeight: 500 }),
    ).toBe(false);
  });
});

describe("chatFsmReducer", () => {
  it("enforces double-send guard and transitions cleanly through tool, permission, abort, and done", () => {
    expect(initialChatFsmState.phase).toBe("IDLE");
    expect(canSubmitPrompt(initialChatFsmState.phase)).toBe(true);

    const streaming = chatFsmReducer(initialChatFsmState, { type: "SEND_MESSAGE" });
    expect(streaming.phase).toBe("STREAMING");
    expect(canSubmitPrompt(streaming.phase)).toBe(false);
    expect(isTurnActive(streaming.phase)).toBe(true);

    // Duplicate SEND_MESSAGE while streaming is ignored
    const duplicate = chatFsmReducer(streaming, { type: "SEND_MESSAGE" });
    expect(duplicate.phase).toBe("STREAMING");

    const toolPhase = chatFsmReducer(streaming, {
      type: "SSE_TOOL_CALL",
      toolName: "fs_edit",
    });
    expect(toolPhase.phase).toBe("EXECUTING_TOOL");

    const permPhase = chatFsmReducer(toolPhase, {
      type: "SSE_PERMISSION_REQUEST",
      prompt: {
        request_id: "req_1",
        session_id: "sess_1",
        action: "fs_edit",
        target: "src/app.py",
        summary: "Edit src/app.py",
        risk_level: "write",
      },
    });
    expect(permPhase.phase).toBe("AWAITING_PERMISSION");

    const resumed = chatFsmReducer(permPhase, { type: "PERMISSION_RESOLVED" });
    expect(resumed.phase).toBe("EXECUTING_TOOL");

    const done = chatFsmReducer(resumed, { type: "SSE_DONE" });
    expect(done.phase).toBe("IDLE");
    expect(canSubmitPrompt(done.phase)).toBe(true);

    const aborted = chatFsmReducer(streaming, { type: "SSE_ABORTED" });
    expect(aborted.phase).toBe("ABORTED");
    expect(canSubmitPrompt(aborted.phase)).toBe(true);

    const errored = chatFsmReducer(streaming, {
      type: "SSE_ERROR",
      message: "Backend timeout",
    });
    expect(errored.phase).toBe("ERROR");
    expect(canSubmitPrompt(errored.phase)).toBe(true);
  });
});

describe("modelMeta instance matching", () => {
  it("matches LM Studio instance suffixes (:2 / @0) and Unsloth quant suffixes (:UD-Q4_K_XL)", () => {
    expect(stripModelInstanceSuffix("unsloth/inkling-2-mini:2")).toBe("unsloth/inkling-2-mini");
    expect(stripModelInstanceSuffix("google/gemma-4-26b-a4b-qat@0")).toBe(
      "google/gemma-4-26b-a4b-qat",
    );
    expect(stripModelInstanceSuffix("Inkling-2-Mini-GGUF:UD-Q4_K_XL")).toBe("Inkling-2-Mini-GGUF");

    const list: LoadedModelInfo[] = [
      {
        model_id: "google/gemma-4-26b-a4b-qat",
        provider: "lmstudio",
        dialect: "gemma4",
        is_loaded: false,
        capability_source: "profile",
        reasoning_ui_mode: "toggle",
        reasoning_levels: ["off", "on"],
        default_reasoning_level: "off",
        supports_preserve_thinking: true,
      },
      {
        model_id: "unsloth/inkling-2-mini:2",
        provider: "lmstudio",
        dialect: "inkling_loop",
        is_loaded: true,
        context_length: 24576,
        capability_source: "profile",
        reasoning_ui_mode: "slider",
        reasoning_levels: ["off", "low", "medium", "high", "xhigh", "max"],
        default_reasoning_level: "low",
        supports_preserve_thinking: true,
      },
    ];
    expect(pickPreferredModel(list)?.model_id).toBe("unsloth/inkling-2-mini:2");
    expect(findMatchingModel(list, "unsloth/inkling-2-mini")?.is_loaded).toBe(true);
    expect(findMatchingModel(list, "unsloth/inkling-2-mini@0")?.model_id).toBe(
      "unsloth/inkling-2-mini:2",
    );
    expect(
      findMatchingModel(
        [
          {
            model_id: "Inkling-2-Mini-GGUF:UD-Q4_K_XL",
            provider: "unsloth",
            dialect: "inkling_loop",
            is_loaded: true,
            context_length: 150528,
            capability_source: "profile",
            reasoning_ui_mode: "slider",
            reasoning_levels: ["off", "low", "medium", "high", "xhigh", "max"],
            default_reasoning_level: "low",
            supports_preserve_thinking: true,
          },
        ],
        "Inkling-2-Mini-GGUF",
      )?.model_id,
    ).toBe("Inkling-2-Mini-GGUF:UD-Q4_K_XL");

    const unslothList: LoadedModelInfo[] = [
      {
        model_id: "unsloth/Inkling-2-Mini-GGUF",
        provider: "unsloth",
        dialect: "inkling_loop",
        is_loaded: true,
        capability_source: "profile",
        reasoning_ui_mode: "slider",
        reasoning_levels: ["off", "low", "medium", "high", "xhigh", "max"],
        default_reasoning_level: "low",
        supports_preserve_thinking: true,
      },
      {
        model_id: "Inkling-2-Mini-GGUF",
        provider: "unsloth",
        dialect: "inkling_loop",
        is_loaded: true,
        context_length: 150528,
        capability_source: "profile",
        reasoning_ui_mode: "slider",
        reasoning_levels: ["off", "low", "medium", "high", "xhigh", "max"],
        default_reasoning_level: "low",
        supports_preserve_thinking: true,
      },
    ];
    expect(pickPreferredModel(unslothList)?.model_id).toBe("Inkling-2-Mini-GGUF");
    expect(findMatchingModel(unslothList, "unsloth/inkling-2-mini")?.model_id).toBe(
      "Inkling-2-Mini-GGUF",
    );
  });
});
