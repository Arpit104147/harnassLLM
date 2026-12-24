import { type RefObject, useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { HarnassClient, SessionInfo, SseEvent } from "../api/client";
import { prepareFile } from "../features/composer/prepareFile";
import type { Choices } from "../features/research/ResearchChoices";
import { isSettled, isWorking } from "../features/research/report";
import type { Research } from "../api/client";
import { newQuestion } from "./timeline";
import type { RunTurn } from "./useTurns";

/** Each session is asked one by one, so an old one only shows how far it came once it is opened */
const ASKED_AT_START = 30;
const CHOICES_KEY = "harnass_research";

function savedChoices(): Choices {
  try {
    return { aim: "auto", web: "auto", depth: "thorough", ...JSON.parse(window.localStorage.getItem(CHOICES_KEY) ?? "{}") };
  } catch {
    return { aim: "auto", web: "auto", depth: "thorough" };
  }
}

/** The researches by session, and what the user can do with the one that is open. */
export function useResearch({
  now,
  sessionId,
  live,
  runTurn,
  report,
  reloadChat,
}: {
  now: RefObject<{ client: HarnassClient | null; activeSession: SessionInfo | null }>;
  sessionId: string | null;
  /** Whether this window gets the events of the open session */
  live: boolean;
  runTurn: RunTurn;
  /** Tell the user what went wrong, if the session is still open */
  report: (sessionId: string, err: unknown) => void;
  /** Read the messages again, because the server saved the report among them */
  reloadChat: (sessionId: string) => Promise<void>;
}) {
  const [all, setAll] = useState<Record<string, Research>>({});
  const [choices, setChoicesState] = useState(savedChoices);
  const chosen = useRef(choices);
  const latest = useRef(all);
  /** Sessions whose research sends its events to this window, which are newer than any other answer */
  const heard = useRef(new Set<string>());

  const setChoices = useCallback((next: Choices) => {
    chosen.current = next;
    setChoicesState(next);
    window.localStorage.setItem(CHOICES_KEY, JSON.stringify(next));
  }, []);
  const keep = useCallback((id: string, research: Research | null) => {
    if (!research && !latest.current[id]) return;
    const { [id]: _before, ...others } = latest.current;
    latest.current = research ? { ...others, [id]: research } : others;
    setAll(latest.current);
  }, []);

  const load = useCallback(
    async (id: string) => {
      try {
        const research = (await now.current.client?.getResearch(id)) ?? null;
        if (!heard.current.has(id)) keep(id, research);
      } catch (err) {
        report(id, err);
      }
    },
    [keep, now, report],
  );
  useEffect(() => {
    if (sessionId) void load(sessionId);
  }, [sessionId, load]);
  /** Find the researches that wait since the last time, for the numbers in the sidebar. */
  const loadNewest = useCallback(
    async (sessions: SessionInfo[]) => {
      for (const { id } of sessions.filter((s) => s.research).slice(0, ASKED_AT_START)) await load(id);
    },
    [load],
  );

  /** Follow a stream that works on a research, and keep what it says about it. */
  const follow = useCallback(
    async (
      begun: Research,
      onEvent: (ev: SseEvent) => void,
      stream: (onEvent: (ev: SseEvent) => void) => Promise<void>,
    ) => {
      const id = begun.session_id;
      heard.current.add(id);
      keep(id, begun);
      try {
        await stream((ev) => {
          if (ev.type === "research") keep(id, ev.data);
          onEvent(ev);
        });
      } finally {
        heard.current.delete(id);
        // The server has the last word: how it ended, or that there is no research after all
        await load(id);
        if (latest.current[id]?.status === "done") await reloadChat(id);
      }
    },
    [keep, load, reloadChat],
  );

  const start = useCallback(
    (question: string, attached: File[] = []) =>
      runTurn(newQuestion(question), async ({ api, session, contextLength, signal, onEvent }) => {
        const files: string[] = [];
        for (const file of attached) {
          signal.throwIfAborted();
          files.push((await api.addAttachment(session.id, await prepareFile(file), "parts")).id);
        }
        const at = new Date().toISOString();
        const begun: Research = {
          id: "", session_id: session.id, question, ...chosen.current, status: "planning", problem: null,
          // The server's rules decide "auto", and say which with the first event
          aim: chosen.current.aim === "auto" ? "find" : chosen.current.aim,
          parts: [], sources: [], files: [], next: [], summary: "", answer: "", note: "", worked_seconds: 0, created_at: at, updated_at: at,
          parts: [], sources: [], files: [], next: [], gaps: [], answer: "", note: "", worked_seconds: 0, created_at: at, updated_at: at,
        };
        const body = { question, ...chosen.current, ...(files.length > 0 && { files }), engine_context_length: contextLength };
        return follow(begun, onEvent, (listen) => api.startResearch(session.id, body, listen, signal));
      }),
    [follow, runTurn],
  );
  /** Go on after a stop, or write the short answer from the parts that are done. */
  const goOn = useCallback(
    (how: "continue" | "finish") =>
      runTurn(null, async ({ api, session, contextLength, signal, onEvent }) => {
        const research = latest.current[session.id];
        if (!research) return;
        const begun: Research = { ...research, status: "running", note: "" };
        const body = { engine_context_length: contextLength };
        await follow(begun, onEvent, (listen) => api.resumeResearch(session.id, how, body, listen, signal));
      }),
    [follow, runTurn],
  );

  /** The sources of the open research as BibTeX or as a list */
  const cite = useCallback(
    async (format: "bibtex" | "text") => {
      const { client, activeSession } = now.current;
      if (!client || !activeSession) return "";
      return (await client.getCitations(activeSession.id, format)).text;
    },
    [now],
  );

  // Said to be at work, but its events do not come here: the server is still pausing it after
  // this window closed the stream, or another window runs it
  const current = (sessionId && all[sessionId]) || null;
  const unheard = !live && current !== null && isWorking(current);
  useEffect(() => {
    if (!unheard || !sessionId) return;
    const timer = window.setInterval(() => void load(sessionId), 700);
    return () => window.clearInterval(timer);
  }, [unheard, sessionId, load]);

  /** How far each research came, such as "2 of 4", while it runs or waits */
  const progress = useMemo(() => {
    const shown: Record<string, string> = {};
    for (const [id, { status, parts }] of Object.entries(all)) {
      if (status === "done" || parts.length === 0) continue;
      shown[id] = `${parts.filter(isSettled).length} of ${parts.length}`;
    }
    return shown;
  }, [all]);

  return { current, progress, choices, setChoices, loadNewest, start, goOn, cite };
}
