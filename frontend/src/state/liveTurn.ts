import type { PermissionPrompt, SseEvent } from "../api/client";
import {
  type AssistantEntry,
  type DividerEntry,
  type TimelineEntry,
  MAX_TRIES,
  addTiming,
  appendText,
  firstLine,
  notesOf,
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
  /** The next step is being written, such as a new file */
  | "drafting"
  | "working"
  | "approval"
  /** The app itself works, such as running the tests of a long job */
  | "app";

/** An answer in progress. Kept per chat, so it carries on while another chat is open. */
export interface LiveTurn {
  controller: AbortController;
  /** The chat up to and including the message being answered. In a long job, up to the answer in progress */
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
  /** Works on a long job. The server pauses it and says how far it came, so the stream stays open */
  job?: boolean;
  /** How many tries each task of the job has, as its level of checks allows */
  tries?: number;
  /** Works on a research, which the research screen shows. The server pauses it in the same way */
  research?: boolean;
  /** The chat gets shorter. The server ends that itself after a stop, so its answer is waited for */
  shortens?: boolean;
  /** Small mistakes are tried in a copy of the project. After a stop, the server still says what it has found */
  mistakes?: boolean;
  /** What the model reads first, if it is not a message of the user */
  reads?: "the task" | "the results";
  /** What the app does while the stage is "app", and what is written while it is "drafting" */
  label?: string;
  /** Live progress of an active read-only `explore` sub-call */
  explore?: {
    reads: number;
    searches: number;
    maps: number;
    action: string;
  };
  /** KV cache status reported at prefill ("Warm", "Re-prefilled", "Cold") */
  kvStatus?: string;
  /** When the first thinking or answer token arrived for live tok/s estimation */
  firstTokenAt?: number;
  /** Total thinking + content characters received in the current step */
  writtenChars?: number;
}

export function newTurn(controller: AbortController, timeline: TimelineEntry[], now: number): LiveTurn {
  return {
    controller,
    timeline,
    answer: newAnswer(),
    stage: "preparing",
    startedAt: now,
    stageStartedAt: now,
    step: 1,
    permissionPrompt: null,
  };
}

let shown = 0;
/** For what is on screen before the server has given it an ID */
const newId = () => `new_${++shown}`;

function newAnswer(): AssistantEntry {
  return {
    kind: "assistant",
    id: newId(),
    parts: [],
    notices: [],
    createdAt: new Date().toISOString(),
  };
}

/** The chat with the answer below it, unless there is nothing in it to show. */
export function withAnswer(turn: LiveTurn, end: Partial<AssistantEntry> = {}): TimelineEntry[] {
  const answer = { ...turn.answer, ...end };
  answer.notices = [...turn.answer.notices, ...(end.notices ?? [])];
  const empty =
    !answer.parts.length && !answer.notices.length && !answer.memory && !answer.gotLong && !answer.error && !answer.cutOff && !answer.stopped;
  return empty ? turn.timeline : [...turn.timeline, answer];
}

/** Close the answer and begin the next one below a line that says what it is about. */
function nextAnswer(turn: LiveTurn, line: Omit<DividerEntry, "kind" | "id">): LiveTurn {
  const divider: DividerEntry = { kind: "divider", id: newId(), ...line };
  return { ...turn, timeline: [...withAnswer(turn), divider], answer: newAnswer(), step: 1 };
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
      if (["task_list", "save_point", "tests", "research", "waiting"].includes(ev.data.stage)) {
        return { ...turn, stage: "app", stageStartedAt: now, label: ev.data.label };
      }
      if (ev.data.stage === "small_mistakes") {
        return { ...turn, stage: "app", stageStartedAt: now, label: ev.data.label, mistakes: true };
      }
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
        kvStatus: ev.data.kv_status ?? undefined,
        firstTokenAt: undefined,
        writtenChars: 0,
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
        firstTokenAt: turn.firstTokenAt ?? now,
        writtenChars: (turn.writtenChars ?? 0) + ev.data.delta.length,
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
        firstTokenAt: turn.firstTokenAt ?? now,
        writtenChars: (turn.writtenChars ?? 0) + ev.data.delta.length,
        answer: { ...answer, parts: appendText(parts, "text", ev.data.delta) },
      };
    }
    case "content_recalled":
      return {
        ...enter(turn, "thinking", now),
        writtenChars: Math.max(0, (turn.writtenChars ?? 0) - ev.data.text.length),
        answer: { ...answer, parts: removeTrailingText(answer.parts, ev.data.text) },
      };
    case "tool_writing": {
      const { tool, target, lines } = ev.data;
      // The other steps have only a few words and are there at once
      const label =
        tool === "edit" && target
          ? `Writing ${target}${lines > 1 ? ` · ${lines} lines` : ""}`
          : tool === "run" ? "Writing a command" : "";
      return label ? { ...enter(turn, "drafting", now), label } : turn;
    }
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
        explore: ev.data.tool_name === "explore" ? undefined : turn.explore,
        answer: { ...answer, parts: setToolResult(answer.parts, ev.data) },
      };
    case "permission_request":
      return { ...enter(turn, "approval", now), permissionPrompt: ev.data };
    case "telemetry":
      return {
        ...turn,
        answer: { ...answer, timing: addTiming(answer.timing, ev.data.timing) },
      };
    case "files": {
      // The question shows how the model got each file
      const { attachments, sources } = ev.data;
      const at = turn.timeline.map((entry) => entry.kind).lastIndexOf("user");
      const timeline = attachments.length
        ? turn.timeline.map((entry, idx) => (idx === at && entry.kind === "user" ? { ...entry, attachments } : entry))
        : turn.timeline;
      return { ...turn, timeline, answer: { ...answer, sources } };
    }
    case "memory": {
      const memory = notesOf(ev.data.message_id, ev.data.notes);
      if (ev.data.of === "answer") return { ...turn, answer: { ...answer, memory: [...(answer.memory ?? []), ...memory] } };
      const at = turn.timeline.map((entry) => entry.kind).lastIndexOf("user");
      const timeline = turn.timeline.map((entry, idx) => (idx === at && entry.kind === "user" ? { ...entry, memory } : entry));
      return { ...turn, timeline };
    }
    case "tasks": {
      const at = turn.timeline.map((entry) => entry.kind).lastIndexOf("user");
      const timeline = turn.timeline.map((entry, idx) =>
        idx === at && entry.kind === "user" ? { ...entry, tasks: ev.data.items } : entry,
      );
      return { ...turn, timeline };
    }
    case "skill_routed":
      return { ...turn, answer: { ...answer, skill: [answer.skill, ev.data.name].filter(Boolean).join(",") } };
    case "rollover":
      if (ev.data.kind === "suggested") {
        return { ...turn, answer: { ...answer, gotLong: true } };
      }
      if (!ev.data.triggered) return turn;
      if (ev.data.kind === "compress") {
        return note(
          turn,
          `The model summarized older messages (${ev.data.before_tokens} to ${ev.data.after_tokens} tokens).`,
        );
      }
      if (ev.data.fallback_note) {
        const instead =
          ev.data.kind === "fast_compress" ? "the app wrote a short summary itself" : "older messages were only archived";
        return note(
          turn,
          `Smart compress did not finish, so ${instead} (${ev.data.before_tokens} to ${ev.data.after_tokens} tokens).`,
        );
      }
      if (ev.data.kind === "fast_compress") {
        return note(
          turn,
          `Fast-compressed older messages (${ev.data.before_tokens} to ${ev.data.after_tokens} tokens).`,
        );
      }
      return note(
        turn,
        `Older messages were archived to save space (${ev.data.before_tokens} to ${ev.data.after_tokens} tokens).`,
      );
    case "research":
      return turn.research ? turn : { ...turn, research: true };
    case "job": {
      const next = turn.job && turn.tries === ev.data.most_tries ? turn : { ...turn, job: true, tries: ev.data.most_tries };
      // Paused in the middle of an answer, which the server saves as stopped
      return ev.data.status === "paused" && answer.parts.length > 0 && turn.stage !== "app"
        ? note(next, "Stopped")
        : next;
    }
    case "job_task": {
      const { index, count, title, attempt } = ev.data;
      const start = { startedAt: now, stage: "preparing", stageStartedAt: now } as const;
      const last = turn.timeline[turn.timeline.length - 1];
      if (attempt > 1 && last?.kind === "divider" && last.failedCheck) {
        const line = { ...last, text: `${last.text} Try ${attempt} of ${turn.tries ?? MAX_TRIES}` };
        return { ...turn, ...start, timeline: [...turn.timeline.slice(0, -1), line], reads: "the results" };
      }
      return { ...nextAnswer(turn, { text: `Task ${index} of ${count}: ${title}` }), ...start, reads: "the task" };
    }
    case "job_check":
      // Tests that pass show up in the list of tasks, and need no line here
      return ev.data.good ? turn : nextAnswer(turn, { text: firstLine(ev.data.for_user), failedCheck: true });
    case "test_check":
      return ev.data.for_user
        ? nextAnswer(turn, {
            text: ev.data.for_user,
            failedCheck: !ev.data.good,
            tone: !ev.data.good ? "fail" : (ev.data.outcome ?? "passed") === "passed" ? "pass" : "open",
            detail: ev.data.detail,
          })
        : turn;
    case "report":
      return nextAnswer(turn, { text: ev.data.for_user, tone: "circle", detail: ev.data.detail });
    case "verify_nudge": {
      const files = ev.data.files ?? [];
      const text =
        files.length === 1
          ? `Checking ${files[0]} with a command`
          : files.length > 1
            ? `Checking ${files.length} edited files with a command`
            : "Checking edited code with a command";
      return nextAnswer(turn, { text, tone: "verify" });
    }
    case "explore_step":
      return {
        ...enter(turn, "working", now),
        explore: ev.data.done
          ? undefined
          : {
              reads: ev.data.reads,
              searches: ev.data.searches,
              maps: ev.data.maps,
              action: ev.data.current_action,
            },
      };
    case "done": {
      if (!turn.job || !ev.data.message) return turn;
      const last = turn.timeline[turn.timeline.length - 1];
      const repeats = last?.kind === "divider" && last.failedCheck; // after the last try, the message says it too
      const before = repeats ? { ...turn, timeline: turn.timeline.slice(0, -1) } : turn;
      return nextAnswer(before, { text: ev.data.message });
    }
    default:
      return turn;
  }
}
