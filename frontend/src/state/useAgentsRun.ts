import { useEffect, useRef } from "react";
import { AGENTS_STARTED } from "../api/agents";
import type { HarnassClient } from "../api/client";

const LOOK_EVERY_MS = 2_000;

/**
 * Watches the agents of the open chat, also while the Tasks tab is closed, and says when they have ended.
 * It asks once when the chat is opened, and goes on only while agents are at work.
 */
export function useAgentsRun(client: HarnassClient | null, sessionId: string | null, onEnded: (sessionId: string) => void) {
  const ended = useRef(onEnded);
  ended.current = onEnded;
  useEffect(() => {
    if (!client || !sessionId) return;
    let gone = false;
    let atWork = false;
    let timer = 0;
    const look = async () => {
      window.clearTimeout(timer);
      const running = await client.agentsStatus(sessionId).then(
        (status) => status.running,
        () => atWork,
      );
      if (gone) return;
      window.clearTimeout(timer);
      if (atWork && !running) ended.current(sessionId);
      atWork = running;
      if (running) timer = window.setTimeout(() => void look(), LOOK_EVERY_MS);
    };
    const started = () => {
      atWork = true; // they can be done before the first look
      void look();
    };
    void look();
    window.addEventListener(AGENTS_STARTED, started);
    return () => {
      gone = true;
      window.clearTimeout(timer);
      window.removeEventListener(AGENTS_STARTED, started);
    };
  }, [client, sessionId]);
}
