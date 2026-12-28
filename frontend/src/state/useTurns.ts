import { useCallback, useEffect, useRef, useState } from "react";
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
/**
 * Asks something in the open chat, or in the one given at the end. Says why a question did not reach the
 * server. Then it is saved nowhere, and has to go back into the message box.
 */
export type RunTurn = (
  question: UserEntry | null,
  ask: (asking: Asking) => Promise<void>,
  into?: SessionInfo,
) => Promise<string | null>;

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
  const pendingFrame = useRef<number | null>(null);

  const cancelPendingFrame = useCallback(() => {
    if (pendingFrame.current !== null && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(pendingFrame.current);
    }
    pendingFrame.current = null;
  }, []);

  useEffect(() => cancelPendingFrame, [cancelPendingFrame]);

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
      cancelPendingFrame();
      viewedId.current = id;
      const turn = id ? (liveTurns.current.get(id) ?? null) : null;
      setLive(turn);
      setTimeline(turn?.timeline ?? []);
    },
    [cancelPendingFrame, setTimeline],
  );

  /** Show the next state of an answer, or one that just began. Pass `batch` for high-frequency deltas. */
  const showTurn = useCallback(
    (id: string, turn: LiveTurn, batch = false) => {
      liveTurns.current.set(id, turn);
      const status: LiveStatus = turn.permissionPrompt ? "approval" : "running";
      setLiveStatus((prev) => (prev[id] === status ? prev : { ...prev, [id]: status }));
      if (viewedId.current !== id) return;
      if (batch && typeof requestAnimationFrame === "function") {
        if (pendingFrame.current === null) {
          pendingFrame.current = requestAnimationFrame(() => {
            pendingFrame.current = null;
            const activeId = viewedId.current;
            if (!activeId) return;
            const latest = liveTurns.current.get(activeId);
            if (!latest) return;
            setLive(latest);
            if (timelineRef.current !== latest.timeline) setTimeline(latest.timeline);
          });
        }
        return;
      }
      cancelPendingFrame();
      setLive(turn);
      if (timelineRef.current !== turn.timeline) setTimeline(turn.timeline);
    },
    [cancelPendingFrame, setTimeline],
  );
  const dropTurn = useCallback(
    (id: string) => {
      if (viewedId.current === id) {
        cancelPendingFrame();
        setLive(null);
      }
      liveTurns.current.delete(id);
      setLiveStatus(({ [id]: _done, ...others }) => others);
    },
    [cancelPendingFrame],
  );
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
