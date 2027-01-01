import { describe, expect, it } from "vitest";
import type { SseEvent, StoredMessage } from "../api/client";
import { type LiveTurn, applyTurnEvent, newTurn, withAnswer } from "../state/liveTurn";
import { type AssistantEntry, answerText, buildTimeline, newQuestion } from "../state/timeline";
import {
  dayGroup,
  describeTool, describeTools,
  effortName,
  formatSeconds,
  formatWorked,
  modelName,
  readDiff,
  readableMessages,
} from "../utils/describe";
import { chatToMarkdown } from "../utils/exportChat";
import { aJob } from "./samples";

function row(id: number, message: Partial<StoredMessage["message"]>, archived = false) {
  return {
    id,
    session_id: "s",
    turn_index: 1,
    is_archived: archived,
    message: { role: "user", content: "", ...message },
  } as StoredMessage;
}

const read = (id: string, path: string) => ({ id, name: "fs_read", arguments: { path } });

describe("saved messages", () => {
  it("joins the steps of one turn into one answer, in order", () => {
    const entries = buildTimeline([
      row(1, { content: "go" }),
      row(2, { role: "assistant", thinking: "hm", tool_calls: [read("a", "x.py")] } as never),
      row(3, { role: "tool", tool_call_id: "a", name: "fs_read", content: "data" }),
      row(4, { role: "assistant", content: "Found it.", tool_calls: [read("b", "y.py")] } as never),
      row(5, { role: "tool", tool_call_id: "b", name: "fs_read", content: "ERROR: gone" }),
      row(6, { role: "assistant", content: "Done." }),
      row(7, { content: "thanks" }),
    ]);
    expect(entries.map((e) => e.kind)).toEqual(["user", "assistant", "user"]);
    const answer = entries[1] as AssistantEntry;
    expect(answer.parts.map((p) => p.kind)).toEqual(["thinking", "tools", "text", "tools", "text"]);
    const steps = answer.parts.flatMap((p) => (p.kind === "tools" ? p.items : []));
    expect(steps[0].result).toMatchObject({ ok: true, output: "data" });
    expect(steps[1].result).toMatchObject({ ok: false, error: "gone" });
    expect(answerText(answer)).toBe("Found it.\n\nDone.");
    expect(entries[2]).toMatchObject({ messageId: 7 });
  });

  it("shows what came of the agents as one entry of the app, with their goal", () => {
    const entries = buildTimeline([
      row(1, { content: "Hi" }),
      row(2, { role: "assistant", content: "Hello.", model_id: "cloud/openai/gpt-5" }),
      row(3, { name: "agents_goal", content: "Goal for the agents: Build it" }),
      row(4, { role: "assistant", name: "agents_result", content: "[Result of the agents, written by the app.]\n\n**Done.** [link](a)" }),
      row(5, { content: "What did they do?" }),
      row(6, { role: "assistant", content: "They built it.", model_id: "cloud/openai/gpt-5" }),
    ]);
    expect(entries.map((e) => [e.kind, e.id])).toEqual([
      ["user", "m_1"], ["assistant", "m_2"], ["assistant", "m_4"], ["user", "m_5"], ["assistant", "m_6"],
    ]);
    expect(entries[2]).toMatchObject({ agents: { goal: "Build it" }, messageId: 4, parts: [{ kind: "text", text: "**Done.** [link](a)" }] });
    expect(entries[1]).not.toHaveProperty("agents");
    const saved = chatToMarkdown("Chat", entries);
    expect(saved).toContain("## Agents\n\nGoal: Build it\n\n**Done.** [link](a)");
    expect(saved).not.toContain("written by the app");
  });

  it("goes on with an answer after the app asked for the change that it only described", () => {
    const [question, answer, ...more] = buildTimeline([
      row(1, { role: "user", content: "Fix it." }),
      row(2, { role: "assistant", content: "It has to be 1." }),
      row(3, { role: "user", name: "act_now", content: "[If you have not made this change yet ...]" }),
      row(4, { role: "assistant", content: "Done." }),
    ]);
    expect(more).toEqual([]);
    expect(question).toMatchObject({ kind: "user", text: "Fix it." });
    expect(answer).toMatchObject({ parts: [{ kind: "text", text: "It has to be 1.\n\nDone." }] });
  });

  it("does not call an answer cut off while the app lets the model go on after a long thought", () => {
    const rows = [
      row(1, { role: "user", content: "Add invoices." }),
      row(2, { role: "assistant", name: "cut_off", content: "", thinking: "First a class, or not?" }),
    ];
    expect(buildTimeline(rows)[1]).toMatchObject({ cutOff: true });
    rows.push(row(3, { role: "user", name: "act_now", content: "Your thinking became so long ..." }));
    expect(buildTimeline(rows)[1]).toMatchObject({ cutOff: false });
  });

  it("shows stopped, failed and cut-off answers, and where the archive ends", () => {
    const entries = buildTimeline([
      row(1, { content: "a" }, true),
      row(2, { content: "b" }),
      row(3, { role: "assistant", name: "stream_aborted", content: "[Aborted by user]" }),
      row(4, { content: "c" }),
      row(5, { role: "assistant", name: "stream_error", content: "Half\n\n[Stream error: lost]" }),
      row(6, { content: "d" }),
      row(7, { role: "assistant", name: "cut_off", content: "First" }),
    ]);
    expect(entries.map((e) => e.kind)).toEqual([
      "user", "divider", "user", "assistant", "user", "assistant", "user", "assistant",
    ]);
    expect(entries[3]).toMatchObject({ notices: ["Stopped"], parts: [] });
    expect(entries[5]).toMatchObject({ error: "lost", parts: [{ kind: "text", text: "Half" }] });
    expect(entries[7]).toMatchObject({ cutOff: true });
  });

  it.each([
    ["[Stopped after 60 steps.]", "Stopped after 60 steps."],
    ["[Stopped, because it was going in circles.]", "Stopped, because it was going in circles."],
    ["[Stopped, because the same error kept coming back.]", "Stopped, because the same error kept coming back."],
    ["[Stopped: reached max_steps_per_turn (12) limit.]", "Stopped after 12 steps."],
  ])("says why the app ended an answer: %s", (content, stopped) => {
    const entries = buildTimeline([
      row(1, { content: "a" }),
      row(2, { role: "assistant", content: "Looking.", tool_calls: [{ id: "t", name: "read", raw_text: "", repaired: false }] }),
      row(3, { role: "tool", tool_call_id: "t", name: "read", content: "data" }),
      row(4, { role: "assistant", name: "stream_stopped", content }),
      row(5, { content: "b" }),
      row(6, { role: "assistant", content: "Done." }),
    ]);
    expect(entries[1]).toMatchObject({ stopped, cutOff: false });
    expect(answerText(entries[1] as AssistantEntry)).toBe("Looking.");
    expect(entries[3]).toMatchObject({ stopped: undefined });
  });
});

it("adds up the times of all steps, and keeps the first step's first token", () => {
  const timing = (read: number, wrote: number) => ({
    read_tokens: read,
    read_ms: read * 10,
    first_token_ms: read * 11,
    written_tokens: wrote,
    write_ms: wrote * 100,
    guessed_tokens: 2,
    estimated: false,
  });
  const [, answer] = buildTimeline([
    row(1, { content: "go" }),
    row(2, { role: "assistant", tool_calls: [read("a", "x.py")], timing: timing(100, 5) } as never),
    row(3, { role: "tool", tool_call_id: "a", content: "ok" }),
    row(4, { role: "assistant", content: "done", timing: timing(20, 10) } as never),
  ]) as AssistantEntry[];
  expect(answer.timing).toEqual({
    read_tokens: 120,
    read_ms: 1200,
    first_token_ms: 1100,
    written_tokens: 15,
    write_ms: 1500,
    guessed_tokens: 4,
    estimated: false,
  });
});

describe("answers in progress", () => {
  const start: LiveTurn = {
    controller: new AbortController(),
    timeline: [{ kind: "user", id: "u", text: "go", attachments: [] }],
    answer: { kind: "assistant", id: "a", parts: [], notices: [] },
    stage: "preparing",
    startedAt: 0,
    stageStartedAt: 0,
    step: 1,
    permissionPrompt: null,
  };
  const play = (events: SseEvent[]) =>
    events.reduce((turn, ev, idx) => applyTurnEvent(turn, ev, (idx + 1) * 1000), start);

  it("follows reading, thinking, writing and tools", () => {
    const reading = play([
      { type: "status", data: { stage: "prefill", label: "", step: 1, user_message_id: 9, expected_seconds: 12 } },
      { type: "prompt_progress", data: { fraction: 0.62, seconds_left: 9 } },
    ]);
    expect(reading).toMatchObject({
      stage: "reading",
      expectedSeconds: 12,
      progress: { fraction: 0.62, secondsLeft: 9 },
    });
    expect(reading.timeline[0]).toMatchObject({ messageId: 9 });

    const done = play([
      { type: "thinking_delta", data: { delta: "\nlet me " } },
      { type: "thinking_delta", data: { delta: "see" } },
      { type: "content_delta", data: { delta: "I will read it." } },
      { type: "tool_call", data: read("a", "x.py") },
      { type: "tool_result", data: { tool_call_id: "a", tool_name: "fs_read", ok: true, output: "d" } },
      { type: "content_delta", data: { delta: "Done." } },
    ]);
    expect(done.stage).toBe("writing");
    expect(done.answer.parts).toMatchObject([
      { kind: "thinking", text: "let me see", seconds: 2 },
      { kind: "text", text: "I will read it." },
      { kind: "tools", items: [{ result: { ok: true } }] },
      { kind: "text", text: "Done." },
    ]);
  });

  it("loads the model first, then starts to read", () => {
    const loading = play([{ type: "model_loading", data: { model: "Tiny", fraction: 0.5 } }]);
    expect([loading.stage, loading.loading?.fraction]).toEqual(["loading", 0.5]);
    const reading = play([
      { type: "model_loading", data: { model: "Tiny", fraction: 1 } },
      { type: "prompt_progress", data: { fraction: 0.2, seconds_left: 4 } },
    ]);
    expect([reading.stage, reading.progress?.secondsLeft]).toEqual(["reading", 4]);
  });

  it("moves text that was really thinking out of the answer", () => {
    const turn = play([
      { type: "content_delta", data: { delta: "The user " } },
      { type: "content_delta", data: { delta: "wants hi." } },
      { type: "content_recalled", data: { text: "The user wants hi." } },
      { type: "thinking_delta", data: { delta: "The user wants hi." } },
      { type: "content_delta", data: { delta: "Hi!" } },
    ]);
    expect(turn.answer.parts).toMatchObject([
      { kind: "thinking", text: "The user wants hi." },
      { kind: "text", text: "Hi!" },
    ]);
  });
});

it("shows what the app found in older messages, also after a reload", () => {
  const skill_note = "[SKILL: explain]\n1. Be short.\n\n[From earlier in this chat, already looked up for you]\n- The user said: \"The port is 48151.\"";
  const [, answer, , thanks] = buildTimeline([
    row(1, { role: "user", content: "Which port?", skill_note }),
    row(2, { role: "assistant", content: "48151." }),
    row(3, { role: "user", content: "Thanks" }),
    row(4, { role: "assistant", content: "Sure." }),
  ]) as AssistantEntry[];
  expect(answer.parts).toMatchObject([
    { kind: "tools", items: [{ call: { name: "recall" }, result: { ok: true, output: expect.stringMatching(/^\[From.*48151\."$/s) } }] },
    { kind: "text", text: "48151." },
  ]);
  expect(thanks.parts).toHaveLength(1);
});

describe("a long job in the conversation", () => {
  const texts = (entries: { kind: string }[]) =>
    entries.map((e) => (e as { text?: string }).text ?? answerText(e as AssistantEntry));
  const LINES = [
    "Make it better", "I looked around.",
    "Task 1 of 2: Read the notes", "It has three commands.",
    "Task 2 of 2: Add the store", "Added.", "2 tests fail: test_total, test_tax. Try 2 of 3", "Fixed one.",
    "1 test fails: test_tax. Try 3 of 3", "Fixed both.",
  ];
  const task = (index: number, title: string, attempt = 1): SseEvent => ({
    type: "job_task", data: { index, count: 2, title, attempt },
  });
  const say = (delta: string): SseEvent => ({ type: "content_delta", data: { delta } });
  const failed = (for_user: string, attempt: number): SseEvent => ({
    type: "job_check", data: { good: false, for_user, attempt },
  });

  function play(events: SseEvent[], from: Partial<LiveTurn> = {}) {
    const first = { ...newTurn(new AbortController(), [], 0), ...from };
    return events.reduce((turn, ev, i) => applyTurnEvent(turn, ev, (i + 1) * 1000), first);
  }

  it("starts every task and every new try below a line of its own", () => {
    const question = newQuestion("Make it better");
    const planned = play([{ type: "job", data: aJob({ status: "planning" }) }, say("I looked around.")], { timeline: [question] });
    expect(planned.job).toBe(true);
    const turn = play(
      [
        task(1, "Read the notes"), say("It has three commands."),
        { type: "job_check", data: { good: true, for_user: "All tests pass.", attempt: 1 } },
        task(2, "Add the store"), say("Added."), failed("2 tests fail: test_total, test_tax.", 1),
        task(2, "Add the store", 2), say("Fixed one."), failed("1 test fails: test_tax.", 2),
        task(2, "Add the store", 3), say("Fixed both."),
      ],
      { timeline: withAnswer(planned), job: true },
    );
    expect(texts(withAnswer(turn))).toEqual(LINES);
    expect(new Set(withAnswer(turn).map((e) => e.id)).size).toBe(LINES.length);
  });

  it("looks the same after a reload, without the text for the model", () => {
    const user = (id: number, name: string, content: string, archived = false) => row(id, { name, content }, archived);
    const answer = (id: number, content: string, archived = false) => row(id, { role: "assistant", content }, archived);
    const entries = buildTimeline([
      user(1, "job_goal", "Make it better", true), answer(2, "I looked around.", true),
      user(3, "job_task", "Task 1 of 2: Read the notes\n\nThe goal: Make it better", true),
      answer(4, "It has three commands.", true),
      user(5, "job_task", "Task 2 of 2: Add the store\nDone so far: Read the notes"), answer(6, "Added."),
      user(7, "job_check", "2 tests fail: test_total, test_tax.\n\nFirst error:\nassert 1 == 2"), answer(8, "Fixed one."),
      user(9, "job_check", "1 test fails: test_tax.\n\nFirst error:\nassert 3 == 4"), answer(10, "Fixed both."),
    ]);
    expect(texts(entries)).toEqual(LINES);
    expect(entries.map((e) => e.kind).filter((k) => k === "user")).toHaveLength(1);
  });

  it("marks an answer that was cut short by a pause", () => {
    const paused: SseEvent = { type: "job", data: aJob({ status: "paused" }) };
    expect(play([task(1, "A"), say("Let me"), paused]).answer.notices).toEqual(["Stopped"]);
    const tests: SseEvent = { type: "status", data: { stage: "tests", label: "Running the tests" } };
    expect(play([task(1, "A"), say("Done."), tests, paused]).answer.notices).toEqual([]);
  });

  it("says what is read and what the app does itself", () => {
    const turn = play([task(1, "Read the notes")]);
    expect(turn).toMatchObject({ stage: "preparing", reads: "the task", startedAt: 1000 });
    const tests = play([task(1, "Read the notes"), { type: "status", data: { stage: "tests", label: "Running the tests" } }]);
    expect(tests).toMatchObject({ stage: "app", label: "Running the tests", stageStartedAt: 2000 });
    const again = play([task(1, "A"), failed("1 test fails: test_a.", 1), task(1, "A", 2)]);
    expect(again).toMatchObject({ stage: "preparing", reads: "the results" });
  });

  it("ends with what there is to say, as a line and not as an answer that can go on", () => {
    const turn = play([task(2, "Add the store"), say("Hm."), { type: "done", data: { message: "Task 2 did not work out." } }], { job: true });
    expect(texts(withAnswer(turn)).at(-1)).toBe("Task 2 did not work out.");
    // The last failed check is part of the message, so it is not said twice
    const failing = play([task(1, "A"), say("Hm."), failed("1 test fails: a.", 3), { type: "done", data: { message: "Task 1 did not work out after 3 tries. 1 test fails: a." } }], { job: true });
    expect(texts(withAnswer(failing))).toEqual(["Task 1 of 2: A", "Hm.", "Task 1 did not work out after 3 tries. 1 test fails: a."]);
    const normal = play([say("Hm."), { type: "done", data: { message: "Stopped after 60 steps." } }]);
    expect(texts(withAnswer(normal))).toEqual(["Hm."]);
  });
});

describe("wording", () => {
  it("sums up steps", () => {
    const items = [read("1", "a"), read("2", "b"), read("3", "a")].map((call) => ({ call }));
    const run = { call: { id: "4", name: "exec_cmd", arguments: { command: "ls" } } };
    expect(describeTools([...items, run])).toBe("Read 2 files, ran 1 command");
    // Today's names and the ones in saved sessions count as the same steps
    const today = (name: string, args: object) => ({ call: { id: name, name, arguments: args as Record<string, unknown> } });
    const now = [today("read", { path: "c" }), today("run", { command: "pwd" }), today("map", { query: "" })];
    expect(describeTools([...items, run, ...now])).toBe("Read 3 files, ran 2 commands, looked at the project map");
    expect(describeTool(today("search", { pattern: "total", path: "src" }))).toBe("Search total in src");
    expect(describeTools([today("recall", {})])).toBe("Looked up earlier messages");
    // An extra tool can have any name and any arguments
    const extra = today("calendar_add", { title: "Dentist", day: 24, guests: ["ann"] });
    expect(describeTool(extra)).toBe('calendar_add title: Dentist, day: 24, guests: ["ann"]');
    expect(describeTools([extra])).toBe("Used calendar_add");
  });

  it("shows saved messages without the headings for the model", () => {
    const saved =
      "# Rollover Chunk: `chunk_001_t001-t002.md` (Turns 1-2)\n- **Topic:** Tea\n\n## Turn 1\n\n### User\nWhich tea?\n\n" +
      "### Assistant (`some/model`)\n## Darjeeling\nIt is light.\n";
    expect(readableMessages(saved)).toBe(
      "## Message 1\n\n**You**\n\nWhich tea?\n\n**Answer**\n\n## Darjeeling\nIt is light.\n",
    );
  });

  it("numbers diff lines and hides the headers", () => {
    const diff = "--- a/x\n+++ b/x\n@@ -41,3 +41,3 @@\n same\n-old\n+new\n+more\n\\ No newline at end of file\n";
    const { added, removed, rows } = readDiff(diff);
    expect([added, removed]).toEqual([2, 1]);
    expect(rows.map((r) => [r.kind, r.line, r.text])).toEqual([
      ["same", 41, "same"],
      ["del", 42, "old"],
      ["add", 42, "new"],
      ["add", 43, "more"],
    ]);
  });

  it("names models, effort, times and days", () => {
    expect(modelName("google/gemma-4-26b-a4b-qat")).toBe("Gemma 4 26B");
    expect(modelName("qwen-agentworld-35b-a3b:2")).toBe("Qwen Agentworld 35B");
    expect(modelName("inkling-2-mini")).toBe("Inkling 2 Mini");
    expect(effortName("xhigh")).toBe("Extra");
    expect(formatSeconds(80.4)).toBe("1 min 20 s");
    expect([42.9, 60, 719, 3600, 4335].map(formatWorked)).toEqual(["42 s", "1 min", "11 min", "1 h", "1 h 12 min"]);
    const now = new Date(2026, 11, 23, 9);
    expect(dayGroup(new Date(2026, 11, 23, 1).toISOString(), now)).toBe("Today");
    expect(dayGroup(new Date(2026, 11, 22, 23).toISOString(), now)).toBe("Yesterday");
    expect(dayGroup(new Date(2026, 11, 18).toISOString(), now)).toBe("This week");
  });
});

describe("a lost connection", () => {
  it("is said while the app waits, and gone with the answer", () => {
    const start = newTurn(new AbortController(), [], 0);
    const label = "No connection to Sarvam. Asking again in 5 s";
    const waiting = applyTurnEvent(start, { type: "status", data: { stage: "waiting", label } }, 1);
    expect(waiting).toMatchObject({ stage: "app", label });
    expect(applyTurnEvent(waiting, { type: "content_delta", data: { delta: "Hi" } }, 2).stage).not.toBe("app");
  });
});

describe("what the app finds in finished work", () => {
  it.each([
    ["Checked the names: 1 mistake", "fail"],
    ["Opened index.html: 2 mistakes", "fail"],
    ["Opened index.html: 1 mistake", "fail"],
    ["Checked in the browser: 1 problem", "fail"],
    ["Checked in the browser: 12 problems", "fail"],
    ["Compared with your task: 9 of 25 rules are done, 16 missing", "fail"],
    ["Opened index.html: it runs without a mistake", "pass"],
    ["Compared with your task: 25 of 25 rules are done", "pass"],
    ["Compared with your task: 21 of 25 rules are done, 4 in doubt", "fail"],
    ["Read the scripts: 1 part does nothing", "fail"],
    ["Read the scripts: 21 parts do nothing", "fail"],
  ])("%s", (line, tone) => {
    const [saved] = buildTimeline([row(1, { role: "user", name: "test_check", content: `${line}\n\n- a.js line 1` })]);
    expect(saved).toMatchObject({ kind: "divider", text: line, tone, detail: "- a.js line 1" });
    const live = applyTurnEvent(newTurn(new AbortController(), [], 0), { type: "test_check", data: { good: tone === "pass", for_user: line, detail: "- a.js line 1" } }, 1);
    expect(live.timeline.at(-1)).toMatchObject({ text: line, tone, detail: "- a.js line 1" });
  });
});

describe("a model that goes in circles", () => {
  const report = "The last steps brought nothing new.\nWhat you did last, and what came back:\n- read a.py (3 times) -> it worked: x = 1";
  const line = "The last steps brought nothing new. The app told the model what went wrong.";
  const step: Partial<StoredMessage["message"]> = {
    role: "assistant",
    content: "I look.",
    tool_calls: [{ id: "c1", name: "read", arguments: { path: "a.py" }, raw_text: "", repaired: false }],
  };

  it("shows the report between the steps, live and after a reload", () => {
    const start = newTurn(new AbortController(), [], 0);
    const turn = applyTurnEvent(start, { type: "report", data: { for_user: line, detail: report } }, 1);
    expect(turn.timeline.at(-1)).toMatchObject({ kind: "divider", text: line, tone: "circle", detail: report });

    const saved = buildTimeline([
      row(1, { role: "user", content: "Fix it" }),
      row(2, step),
      row(3, { role: "tool", tool_call_id: "c1", name: "read", content: "x = 1", skill_note: `[The app looked at your work. ${report}]` }),
      row(4, { role: "assistant", content: "Now I change it." }),
    ]);
    expect(saved.map((e) => e.kind)).toEqual(["user", "assistant", "divider", "assistant"]);
    expect(saved[2]).toMatchObject({ text: line, tone: "circle", detail: report });
  });

  it("shows the list of what has failed already, and the fresh start", () => {
    const failed = "You are going round in circles: this error came before, and these ways have all failed:\n- `x = 1`: KeyError: 'a'";
    const saved = buildTimeline([
      row(1, { role: "user", content: "Fix it" }),
      row(2, step, true),
      row(3, { role: "tool", tool_call_id: "c1", name: "read", content: "ERROR: no", skill_note: `[${failed}]` }, true),
      row(4, { role: "user", name: "fresh_start", content: "The last steps brought nothing new. The model begins again.\n\nThe report" }, true),
      row(5, { role: "assistant", content: "Another way." }),
    ]);
    expect(saved.map((e) => e.kind)).toEqual(["user", "assistant", "divider", "divider", "assistant"]);
    expect(saved[2]).toMatchObject({ text: "An error came back that was there before. The app told the model what went wrong.", detail: failed });
    expect(saved[3]).toMatchObject({ text: "The last steps brought nothing new. The model begins again.", tone: "circle", detail: "The report" });
  });
});

describe("tests after an answer", () => {
  it("shows what they said, live and after a reload", () => {
    const start = { ...newTurn(new AbortController(), [], 0) };
    const turn = applyTurnEvent(start, { type: "test_check", data: { good: false, for_user: "1 test fails: a." } }, 1);
    expect(turn.timeline.at(-1)).toMatchObject({ kind: "divider", text: "1 test fails: a.", failedCheck: true });

    const saved = buildTimeline([row(1, { role: "user", name: "test_check", content: "1 test fails: a.\n\nFix it." })]);
    expect(saved).toEqual([
      { kind: "divider", id: "m_1", text: "1 test fails: a.", failedCheck: true, tone: "fail", detail: "Fix it." },
    ]);
  });

  it.each([
    ["passed", "All tests pass.", true, "pass"],
    ["failed_before", "1 test fails, the same as before.", true, "open"],
    ["not_checked", "The tests could not run: pytest is not installed.", true, "open"],
    ["not_checked", "The tests did not end within 300 seconds and were stopped.", false, "fail"],
  ] as const)("%s: %s", (outcome, for_user, good, tone) => {
    const start = newTurn(new AbortController(), [], 0);
    const turn = applyTurnEvent(start, { type: "test_check", data: { good, outcome, for_user } }, 1);
    expect(turn.timeline.at(-1)).toMatchObject({ text: for_user, tone, failedCheck: !good });
  });

  it.each([
    "The tests did not end within 300 seconds and were stopped.",
    "The tests could not run: a program is missing or cannot be started (vitest).",
    "The tests were not started: no shell",
    "The tests printed far too much and were stopped.",
    "No tests were found.",
  ])("still says after a reload that something is wrong: %s", (line) => {
    const [saved] = buildTimeline([row(1, { role: "user", name: "test_check", content: `${line}\n\nThey ran before.` })]);
    expect(saved).toMatchObject({ text: line, tone: "fail", failedCheck: true });
  });
});
