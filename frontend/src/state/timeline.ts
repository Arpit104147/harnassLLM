import type {
  Attachment,
  LoadedModelInfo,
  SessionInfo,
  StoredMessage,
  TelemetryEventData,
  ToolCallEventData,
  ToolResultEventData,
} from "../api/client";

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
  archived?: boolean;
}

export interface AssistantEntry {
  kind: "assistant";
  id: string;
  modelId?: string;
  parts: TurnPart[];
  notices: string[];
  error?: string;
  cutOff?: boolean;
  stats?: { tokens: number; perSecond: number | null };
  archived?: boolean;
}

export interface DividerEntry {
  kind: "divider";
  id: string;
  text: string;
}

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

export function answerText(entry: AssistantEntry): string {
  return entry.parts
    .filter((p) => p.kind === "text")
    .map((p) => p.text.trim())
    .join("\n\n");
}

const STREAM_ERROR_RE = /(?:^|\n\n)\[Stream error:\s*([\s\S]+?)\]$/;

/** Turn saved messages into what the chat shows: one entry per question and per answer. */
export function buildTimeline(messages: StoredMessage[]): TimelineEntry[] {
  const entries: TimelineEntry[] = [];
  let answer: AssistantEntry | null = null;
  let sawArchived = false;
  let lastModel = "";

  for (const row of messages) {
    const msg = row.message;
    if (row.is_archived) {
      sawArchived = true;
    } else if (sawArchived) {
      sawArchived = false;
      answer = null;
      entries.push({
        kind: "divider",
        id: `archive_${row.id}`,
        text: "Older messages were moved to the archive. The model can still look them up.",
      });
    }

    if (msg.role === "user") {
      answer = null;
      entries.push({
        kind: "user",
        id: `m_${row.id}`,
        messageId: row.id,
        text: msg.content ?? "",
        attachments: msg.attachments ?? [],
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
      });
      continue;
    }
    if (msg.role !== "assistant") continue;

    if (msg.model_id && lastModel && msg.model_id !== lastModel) {
      answer = null;
      entries.push({
        kind: "divider",
        id: `model_${row.id}`,
        text: `Model changed to ${msg.model_id}`,
      });
    }
    lastModel = msg.model_id || lastModel;
    if (!answer) {
      answer = {
        kind: "assistant",
        id: `m_${row.id}`,
        modelId: msg.model_id ?? undefined,
        parts: [],
        notices: [],
        archived: row.is_archived,
      };
      entries.push(answer);
    }

    let text = msg.content ?? "";
    if (msg.name === "stream_error") {
      const match = text.match(STREAM_ERROR_RE);
      answer.error = (match ? match[1] : text).trim();
      text = match ? text.slice(0, match.index) : "";
    } else if (msg.name === "stream_aborted") {
      answer.notices.push("Stopped");
      if (text.trim() === "[Aborted by user]") text = "";
    }
    answer.cutOff = msg.name === "cut_off";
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
    ttft_ms: null,
    prefill_tok_s: null,
    gen_tok_s: null,
    prompt_tokens: sess.last_prompt_tokens || 0,
    completion_tokens: 0,
    hot_tokens_estimate: sess.last_prompt_tokens || 0,
    soft_token_cap: softCap,
    engine_context_length: model?.context_length ?? null,
    kv_cache_status: sess.last_prefix_hash ? "Warm" : "Cold",
  };
}
