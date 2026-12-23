import type { PermissionPrompt, SseEvent } from "../api/client";
import {
  type AssistantEntry,
  type TimelineEntry,
  addTiming,
  appendText,
  appendToolCall,
  removeTrailingText,
  setToolResult,
} from "./timeline";

export type TurnStage =
  | "preparing"
  | "loading"
  | "reading"
  | "thinking"
  | "writing"
  | "working"
  | "approval";

/** An answer in progress. Kept per chat, so it carries on while another chat is open. */
export interface LiveTurn {
  controller: AbortController;
  /** The chat up to and including the message being answered */
  timeline: TimelineEntry[];
  answer: AssistantEntry;
  stage: TurnStage;
  startedAt: number;
  /** When the current stage began, to show how long it takes */
  stageStartedAt: number;
  /** The model that has to be loaded before it can answer */
  loading?: { model: string; fraction: number | null };
  /** Reading the prompt: exact progress from the engine, or an estimate of the whole wait */
  progress?: { fraction: number; secondsLeft: number | null };
  expectedSeconds?: number;
  step: number;
  permissionPrompt: PermissionPrompt | null;
}

function enter(turn: LiveTurn, stage: TurnStage, now: number): LiveTurn {
  return turn.stage === stage ? turn : { ...turn, stage, stageStartedAt: now };
}

function note(turn: LiveTurn, text: string): LiveTurn {
  return { ...turn, answer: { ...turn.answer, notices: [...turn.answer.notices, text] } };
}

/** Apply one event from the server to an answer in progress. */
export function applyTurnEvent(turn: LiveTurn, ev: SseEvent, now: number): LiveTurn {
  const { answer } = turn;
  switch (ev.type) {
    case "status": {
      if (ev.data.stage !== "prefill") return turn;
      const timeline = ev.data.user_message_id
        ? turn.timeline.map((entry, idx) =>
            idx === turn.timeline.length - 1 && entry.kind === "user"
              ? { ...entry, messageId: ev.data.user_message_id }
              : entry,
          )
        : turn.timeline;
      return {
        ...turn,
        timeline,
        stage: "reading",
        stageStartedAt: now,
        step: ev.data.step ?? turn.step,
        progress: undefined,
        expectedSeconds: ev.data.expected_seconds ?? undefined,
      };
    }
    case "model_loading":
      return { ...enter(turn, "loading", now), loading: ev.data };
    case "prompt_progress":
      return {
        ...enter(turn, "reading", now),
        progress: { fraction: ev.data.fraction, secondsLeft: ev.data.seconds_left },
      };
    case "thinking_delta":
      return {
        ...enter(turn, "thinking", now),
        answer: { ...answer, parts: appendText(answer.parts, "thinking", ev.data.delta) },
      };
    case "content_delta": {
      const parts = answer.parts.map((part, idx) =>
        idx === answer.parts.length - 1 && part.kind === "thinking" && part.seconds === undefined
          ? { ...part, seconds: (now - turn.stageStartedAt) / 1000 }
          : part,
      );
      return {
        ...enter(turn, "writing", now),
        answer: { ...answer, parts: appendText(parts, "text", ev.data.delta) },
      };
    }
    case "content_recalled":
      return {
        ...enter(turn, "thinking", now),
        answer: { ...answer, parts: removeTrailingText(answer.parts, ev.data.text) },
      };
    case "tool_call":
      return {
        ...enter(turn, "working", now),
        answer: { ...answer, parts: appendToolCall(answer.parts, ev.data) },
      };
    case "tool_result":
      // Results arrive once every tool has finished, so no approval can still be open
      return {
        ...enter(turn, "working", now),
        permissionPrompt: null,
        answer: { ...answer, parts: setToolResult(answer.parts, ev.data) },
      };
    case "permission_request":
      return { ...enter(turn, "approval", now), permissionPrompt: ev.data };
    case "telemetry":
      return {
        ...turn,
        answer: { ...answer, timing: addTiming(answer.timing, ev.data.timing) },
      };
    case "skill_routed":
      return { ...turn, answer: { ...answer, skill: ev.data.name } };
    case "doom_loop":
      return note(turn, ev.data.message);
    case "rollover":
      if (ev.data.kind === "suggested") {
        return note(turn, "This chat is getting long. Type /compress to shorten it.");
      }
      if (!ev.data.triggered) return turn;
      return note(
        turn,
        `Older messages were archived to save space (${ev.data.before_tokens} to ${ev.data.after_tokens} tokens).`,
      );
    default:
      return turn;
  }
}
