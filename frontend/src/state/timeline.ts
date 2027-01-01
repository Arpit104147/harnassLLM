import type {
  AnswerTiming,
  Attachment,
  ChatGroundingInfo,
  DocumentSource,
  LoadedModelInfo,
  SessionInfo,
  StoredMessage,
  TelemetryEventData,
  ToolCallEventData,
  ToolResultEventData,
} from "../api/client";
import type { MemoryNote } from "../api/v049";
import { tasksFromNote } from "./tasks";

/** What the chat says about the memory, with the message that the server keeps it with */
export type KeptNote = MemoryNote & { messageId: number };
export const notesOf = (messageId: number, notes: MemoryNote[] = []): KeptNote[] => notes.map((note) => ({ ...note, messageId }));

export interface ToolItem {
  call: ToolCallEventData;
  result?: ToolResultEventData;
}

/** What the model did in a turn, in the order it happened. */
export type TurnPart =
  | { kind: "thinking"; text: string; seconds?: number }
  | { kind: "text"; text: string }
  | { kind: "tools"; items: ToolItem[] };

export interface UserEntry {
  kind: "user";
  id: string;
  /** Known once the message is saved; needed to retry or edit it */
  messageId?: number;
  text: string;
  attachments: Attachment[];
  /** What the app made of the message for the model: one line for each task */
  tasks?: string[];
  /** What the app kept in its memory from it, and pinned notes whose code had changed by then */
  memory?: KeptNote[];
  createdAt?: string;
  archived?: boolean;
  /** It did not reach the server, and goes away when something else is sent */
  unsent?: boolean;
}

export function newQuestion(text: string, attachments: Attachment[] = []): UserEntry {
  return { kind: "user", id: `u_${Date.now()}`, text, attachments, createdAt: new Date().toISOString() };
}

export interface AssistantEntry {
  kind: "assistant";
  id: string;
  /** SQLite id of the latest assistant row in this turn; needed to fork from it */
  messageId?: number;
  modelId?: string;
  /** Names of the skills that went along, with commas between them */
  skill?: string;
  /** The passages of attached files that the app gave the model with the question */
  sources?: DocumentSource[];
  parts: TurnPart[];
  notices: string[];
  error?: string;
  /** The chat got long here, and the user wants to choose how it gets shorter */
  gotLong?: boolean;
  /** Belongs to a question that did not reach the server */
  unsent?: boolean;
  cutOff?: boolean;
  /** Why the app ended the answer before the model was done, as a sentence */
  stopped?: string;
  /** The report of a research, which its screen shows in its own way */
  report?: boolean;
  /** What came of the agents of Multi-Agent Mode, written by the app, and what they were asked for */
  agents?: { goal: string };
  /** Reading and writing, summed up over all steps of the answer */
  timing?: AnswerTiming;
  /** Repairs that were proven, which the app keeps in its memory */
  memory?: KeptNote[];
  /** Zero-LLM Chat accuracy / grounding checks computed on the server */
  grounding?: ChatGroundingInfo;
  createdAt?: string;
  archived?: boolean;
}

export interface DividerEntry {
  kind: "divider";
  id: string;
  text: string;
  /** The tests of a long job failed here, and the model tries again below */
  failedCheck?: boolean;
  /** Visual variant for runtime verification banners. "open": nothing could be checked, or it failed before too */
  tone?: "pass" | "fail" | "open" | "verify" | "craft" | "circle";
  /** What the app told the model about it */
  detail?: string;
}

/** The part of a message in a long job that is for the user. The rest is for the model. */
export const firstLine = (text: string) => text.split("\n", 1)[0];

/** How often a long job tries a task before it waits for the user */
export const MAX_TRIES = 3;

export type TimelineEntry = UserEntry | AssistantEntry | DividerEntry;

/** Join text to the last part when it has the same kind, else start a new part. */
export function appendText(parts: TurnPart[], kind: "thinking" | "text", text: string): TurnPart[] {
  if (!text) return parts;
  const last = parts[parts.length - 1];
  if (last?.kind === kind) {
    return [...parts.slice(0, -1), { ...last, text: last.text + text }];
  }
  return [...parts, { kind, text: text.trimStart() }].filter(
    (p) => p.kind === "tools" || p.text,
  ) as TurnPart[];
}

export function appendToolCall(parts: TurnPart[], call: ToolCallEventData): TurnPart[] {
  const last = parts[parts.length - 1];
  if (last?.kind === "tools") {
    return [...parts.slice(0, -1), { ...last, items: [...last.items, { call }] }];
  }
  return [...parts, { kind: "tools", items: [{ call }] }];
}

export function setToolResult(parts: TurnPart[], result: ToolResultEventData): TurnPart[] {
  let done = false;
  return parts.map((part) => {
    if (part.kind !== "tools" || done) return part;
    const idx = part.items.findIndex(
      (item) => !item.result && item.call.id === result.tool_call_id,
    );
    if (idx === -1) return part;
    done = true;
    return {
      ...part,
      items: part.items.map((item, i) => (i === idx ? { ...item, result } : item)),
    };
  });
}

/** Take back text at the end of the answer that turned out to be thinking. */
export function removeTrailingText(parts: TurnPart[], text: string): TurnPart[] {
  const last = parts[parts.length - 1];
  if (last?.kind !== "text") return parts;
  const rest = last.text.endsWith(text)
    ? last.text.slice(0, last.text.length - text.length)
    : text.endsWith(last.text)
      ? ""
      : last.text;
  return rest.trim() ? [...parts.slice(0, -1), { ...last, text: rest }] : parts.slice(0, -1);
}

/** Add the timing of one more step. The first token of the answer is the first step's. */
export function addTiming(
  before: AnswerTiming | undefined,
  step: AnswerTiming | null | undefined,
): AnswerTiming | undefined {
  if (!before || !step) return before ?? step ?? undefined;
  const sum = (a?: number | null, b?: number | null) =>
    a == null && b == null ? null : (a ?? 0) + (b ?? 0);
  return {
    read_tokens: before.read_tokens + step.read_tokens,
    read_ms: sum(before.read_ms, step.read_ms),
    first_token_ms: before.first_token_ms,
    written_tokens: before.written_tokens + step.written_tokens,
    write_ms: sum(before.write_ms, step.write_ms),
    guessed_tokens: before.guessed_tokens + step.guessed_tokens,
    estimated: before.estimated || step.estimated,
  };
}

export function answerText(entry: AssistantEntry): string {
  return entry.parts
    .filter((p) => p.kind === "text")
    .map((p) => p.text.trim())
    .join("\n\n");
}

const STREAM_ERROR_RE = /(?:^|\n\n)\[Stream error:\s*([\s\S]+?)\]$/;

/** Read the reason from a saved stop message. Older versions saved the name of the setting. */
function stopReason(saved: string): string {
  const steps = saved.match(/max_steps_per_turn \((\d+)\)/);
  return steps ? `Stopped after ${steps[1]} steps.` : saved.trim().replace(/^\[|\]$/g, "");
}

/** Turn saved messages into what the chat shows: one entry per question and per answer. */
/** How the text begins that the app found in older messages and added to a question. */
const EARLIER = "[From earlier in this chat";

export function buildTimeline(messages: StoredMessage[]): TimelineEntry[] {
  const entries: TimelineEntry[] = [];
  let answer: AssistantEntry | null = null;
  let earlier = "";
  let sources: DocumentSource[] = [];
  let sawArchived = false;
  let lastModel = "";
  /** Of the task of a long job that the messages belong to */
  let failedTries = 0;
  /** What the user asked the agents for. The result below shows it */
  let agentsGoal = "";

  for (const row of messages) {
    const msg = row.message;
    if (row.is_archived) {
      sawArchived = true;
    } else if (sawArchived && msg.name === "job_task") {
      sawArchived = false; // every task starts without the messages of the one before
    } else if (sawArchived) {
      sawArchived = false;
      answer = null;
      entries.push({
        kind: "divider",
        id: `archive_${row.id}`,
        text: "Older messages were moved to the archive. The parts that fit a new message come back.",
      });
    }

    if (msg.name === "act_now" && answer) {
      // The app asked the model to do what it only described. The answer goes on
      answer.parts = appendText(answer.parts, "text", "\n\n");
      answer.cutOff = false;
      continue;
    }
    if (msg.role === "user") {
      answer = null;
      const note = msg.skill_note ?? "";
      earlier = note.includes(EARLIER) ? note.slice(note.indexOf(EARLIER)) : "";
      sources = msg.sources ?? [];
      if (msg.name === "agents_goal") {
        agentsGoal = (msg.content ?? "").replace(/^Goal for the agents: /, "");
        continue;
      }
      if (msg.name === "test_check") {
        const line = firstLine(msg.content ?? "");
        const failed =
          /\bfail|\bmissing\b|\bin doubt\b|\bdo(?:es)? nothing$|\d (?:mistake|problem)s?$|^The tests (?:did not|could not|were not|printed)\b|^No tests\b/i.test(line);
        const detail = (msg.content ?? "").slice(line.length).trim();
        entries.push({ kind: "divider", id: `m_${row.id}`, text: line, failedCheck: failed, tone: failed ? "fail" : "pass", detail });
        continue;
      }
      if (msg.name === "fresh_start") {
        sawArchived = false; // the steps before it were put away, and the line says so
        const line = firstLine(msg.content ?? "");
        entries.push({ kind: "divider", id: `m_${row.id}`, text: line, tone: "circle", detail: (msg.content ?? "").slice(line.length).trim() });
        continue;
      }
      if (msg.name === "verify_edit") {
        entries.push({ kind: "divider", id: `m_${row.id}`, text: "Checking edited code with a command", tone: "verify" });
        continue;
      }
      if (msg.name === "craft_review") {
        entries.push({ kind: "divider", id: `m_${row.id}`, text: "Reviewing code craft on changed files", tone: "craft" });
        continue;
      }
      if (msg.name === "job_task" || msg.name === "job_check") {
        failedTries = msg.name === "job_task" ? 0 : failedTries + 1;
        const line = firstLine(msg.content ?? "");
        const text = failedTries ? `${line} Try ${failedTries + 1} of ${MAX_TRIES}` : line;
        entries.push({ kind: "divider", id: `m_${row.id}`, text });
        continue;
      }
      entries.push({
        kind: "user",
        id: `m_${row.id}`,
        messageId: row.id,
        text: msg.content ?? "",
        attachments: msg.attachments ?? [],
        ...(note.includes("[TASKS]") && { tasks: tasksFromNote(note) }),
        ...(msg.memory_notes?.length && { memory: notesOf(row.id, msg.memory_notes) }),
        createdAt: msg.created_at,
        archived: row.is_archived,
      });
      continue;
    }

    if (msg.role === "tool") {
      if (!answer) continue;
      const raw = msg.content ?? "";
      const failed = raw.startsWith("ERROR:");
      answer.parts = setToolResult(answer.parts, {
        tool_call_id: msg.tool_call_id ?? "",
        tool_name: msg.name ?? "",
        ok: !failed,
        output: failed ? "" : raw,
        error: failed ? raw.slice(6).trim() : null,
        diff: msg.diff ?? "",
        attachments: msg.attachments ?? [],
      });
      if (msg.skill_note) {
        // The model went in circles here, and the app told it so
        const why = /^\[The app looked at your work\. (.+)/.exec(msg.skill_note)?.[1] ?? "An error came back that was there before.";
        const text = `${why} The app told the model what went wrong.`;
        const detail = msg.skill_note.replace(/^\[(?:The app looked at your work\. )?|\]$/g, "");
        entries.push({ kind: "divider", id: `r_${row.id}`, text, tone: "circle", detail });
        answer = null;
      }
      continue;
    }
    if (msg.role !== "assistant") continue;

    if (msg.name === "agents_result") {
      // The first line only tells the model whose words these are
      const text = (msg.content ?? "").replace(/^\[[^\n]*\]\n+/, "");
      entries.push({
        kind: "assistant",
        id: `m_${row.id}`,
        messageId: row.id,
        agents: { goal: agentsGoal },
        parts: [{ kind: "text", text }],
        notices: [],
        createdAt: msg.created_at,
        archived: row.is_archived,
      });
      answer = null;
      agentsGoal = "";
      continue;
    }

    if (msg.model_id && lastModel && msg.model_id !== lastModel) {
      answer = null;
      entries.push({
        kind: "divider",
        id: `model_${row.id}`,
        text: `Model changed to ${msg.model_id}`,
      });
    }
    lastModel = msg.model_id || lastModel;
    const report = msg.name === "research_report";
    if (!answer || report || answer.report) {
      answer = {
        kind: "assistant",
        id: `m_${row.id}`,
        messageId: row.id,
        ...(report && { report }),
        modelId: msg.model_id ?? undefined,
        skill: msg.routed_skill || undefined,
        parts: [],
        notices: [],
        createdAt: msg.created_at,
        archived: row.is_archived,
      };
      entries.push(answer);
      if (sources.length) {
        answer.sources = sources;
        sources = [];
      }
      if (earlier) {
        const id = `earlier_${row.id}`;
        const lookUp = appendToolCall([], { id, name: "recall", arguments: {} });
        answer.parts = setToolResult(lookUp, { tool_call_id: id, tool_name: "recall", ok: true, output: earlier });
        earlier = "";
      }
    } else {
      answer.messageId = row.id;
      if (!answer.skill && msg.routed_skill) answer.skill = msg.routed_skill;
    }

    if (msg.memory_notes?.length) answer.memory = [...(answer.memory ?? []), ...notesOf(row.id, msg.memory_notes)];

    let text = msg.content ?? "";
    if (msg.name === "stream_error") {
      const match = text.match(STREAM_ERROR_RE);
      answer.error = (match ? match[1] : text).trim();
      text = match ? text.slice(0, match.index) : "";
    } else if (msg.name === "stream_aborted") {
      answer.notices.push("Stopped");
      if (text.trim() === "[Aborted by user]") text = "";
    }
    answer.timing = addTiming(answer.timing, msg.timing);
    answer.cutOff = msg.name === "cut_off";
    answer.stopped = undefined;
    if (msg.name === "stream_stopped") {
      answer.stopped = stopReason(text);
      text = "";
    }
    answer.parts = appendText(answer.parts, "thinking", msg.thinking ?? "");
    answer.parts = appendText(answer.parts, "text", text);
    for (const tc of msg.tool_calls ?? []) {
      answer.parts = appendToolCall(answer.parts, {
        id: tc.id,
        name: tc.name,
        arguments: tc.arguments ?? {},
      });
    }
  }
  return entries;
}

/** Telemetry to show for a chat that has not answered since it was opened. */
export function restingTelemetry(
  sess: SessionInfo,
  softCap: number,
  model: LoadedModelInfo | null,
): TelemetryEventData {
  return {
    provider: sess.provider,
    active_model_id: sess.active_model_id,
    dialect: model?.dialect ?? "generic_openai",
    prompt_tokens: sess.last_prompt_tokens || 0,
    completion_tokens: 0,
    hot_tokens_estimate: sess.last_prompt_tokens || 0,
    soft_token_cap: softCap,
    engine_context_length: model?.context_length ?? null,
    kv_cache_status: sess.last_prefix_hash ? "Warm" : "Cold",
  };
}
