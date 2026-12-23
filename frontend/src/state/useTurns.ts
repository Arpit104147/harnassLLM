import { useCallback, useRef, useState } from "react";
import type { HarnassClient, SessionInfo, SseEvent } from "../api/client";
import type { LiveStatus } from "../features/sidebar/SessionRow";
import { type LiveTurn, withAnswer } from "./liveTurn";
import type { AssistantEntry, TimelineEntry, UserEntry } from "./timeline";

/** What a stream needs once its conversation is saved and the model is chosen */
interface Asking {
  api: HarnassClient;
  session: SessionInfo;
  /** What the model can hold, if its server says so */
  contextLength: number | undefined;
  signal: AbortSignal;
  onEvent: (ev: SseEvent) => void;
  /** Show the question again after it changed, such as when its files were saved */
  changeQuestion: (next: UserEntry) => void;
}
export type RunTurn = (question: UserEntry | null, ask: (asking: Asking) => Promise<void>) => Promise<void>;

/**
 * The messages on screen and the answers in progress. An answer belongs to the chat it was
 * asked in: it goes on while another chat is open, and only reaches the screen in its own.
 */
export function useTurns() {
  const [timeline, setTimelineState] = useState<TimelineEntry[]>([]);
  const [live, setLive] = useState<LiveTurn | null>(null);
  const [liveStatus, setLiveStatus] = useState<Record<string, LiveStatus>>({});
  const viewedId = useRef<string | null>(null);
  const liveTurns = useRef(new Map<string, LiveTurn>());
  const timelineRef = useRef<TimelineEntry[]>([]);

  const setTimeline = useCallback((next: TimelineEntry[]) => {
    timelineRef.current = next;
    setTimelineState(next);
  }, []);
  const addDivider = useCallback(
    (text: string) =>
      setTimeline([...timelineRef.current, { kind: "divider", id: `d_${Date.now()}`, text }]),
    [setTimeline],
  );
  /** Wrap a setter so a late response for a chat that is no longer open is dropped. */
  const ifViewed = useCallback(
    <T,>(id: string, apply: (value: T) => void) =>
      (value: T) => {
        if (viewedId.current === id) apply(value);
      },
    [],
  );

  /** Open another chat. An answer that is in progress there is shown right away. */
  const viewChat = useCallback(
    (id: string | null) => {
      viewedId.current = id;
      const turn = id ? (liveTurns.current.get(id) ?? null) : null;
      setLive(turn);
      setTimeline(turn?.timeline ?? []);
    },
    [setTimeline],
  );

  /** Show the next state of an answer, or one that just began. */
  const showTurn = useCallback(
    (id: string, turn: LiveTurn) => {
      liveTurns.current.set(id, turn);
      const status: LiveStatus = turn.permissionPrompt ? "approval" : "running";
      setLiveStatus((prev) => (prev[id] === status ? prev : { ...prev, [id]: status }));
      if (viewedId.current !== id) return;
      setLive(turn);
      if (timelineRef.current !== turn.timeline) setTimeline(turn.timeline);
    },
    [setTimeline],
  );
  const dropTurn = useCallback((id: string) => {
    liveTurns.current.delete(id);
    setLiveStatus(({ [id]: _done, ...others }) => others);
  }, []);
  /** Take an answer that has ended into the chat. */
  const endTurn = useCallback(
    (id: string, end: Partial<AssistantEntry> = {}) => {
      const turn = liveTurns.current.get(id);
      if (!turn) return;
      dropTurn(id);
      if (viewedId.current !== id) return;
      setLive(null);
      setTimeline(withAnswer(turn, end));
    },
    [dropTurn, setTimeline],
  );

  return {
    timeline, live, liveStatus, viewedId, liveTurns, timelineRef,
    setTimeline, addDivider, ifViewed, viewChat, showTurn, dropTurn, endTurn,
  };
}
