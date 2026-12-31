import { type RefObject, useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { HarnassClient, Job, JobTask, SessionInfo, SseEvent, WentBack } from "../api/client";
import { Refused } from "../api/client";
import { MAX_TRIES, newQuestion } from "./timeline";
import type { RunTurn } from "./useTurns";

/** A task in the list. `key` stays the same when a task that was just added gets its ID. */
export type ListedTask = JobTask & { key?: string };
export type ListedJob = Omit<Job, "tasks"> & { tasks: ListedTask[] };

const SAVE_AFTER_MS = 600;
const keyOf = (task: ListedTask) => task.key ?? task.id;

let added = 0;
export function newTask(): ListedTask {
  return {
    id: "", key: `added_${++added}`, title: "", details: "", status: "open", result: "", check: "", tries: 0,
    save_point: null, started_at: null, ended_at: null, depends_on: [], blocked_reason: "",
  };
}

export const isFinished = (task: JobTask) => task.status === "done" || task.status === "skipped";
export const isBegun = (job: ListedJob) => job.tasks.some((task) => task.started_at);
/** Added, but nothing was written yet. It does not count and is not saved. */
export const isBlank = (task: JobTask) => !task.id && !task.title.trim() && !task.details.trim();
export const countOf = (job: ListedJob) => job.tasks.filter((task) => !isBlank(task)).length;
export const canBeSaved = (job: ListedJob) => job.tasks.every((task) => isBlank(task) || task.title.trim());

/** The job is gone, or runs by now, so what this window shows is not true any more */
const isOutdated = (err: unknown) => err instanceof Refused && [404, 409].includes(err.status);

/** Take over what the server saved, but keep what the user has written and set by this moment. */
function mergeSaved(now: ListedJob, sent: ListedTask[], saved: Job): ListedJob {
  const known = new Set(sent.map((task) => task.id));
  const fresh = saved.tasks.filter((task) => !known.has(task.id));
  const answers = new Map(
    sent.map((task) => [keyOf(task), task.id ? saved.tasks.find((t) => t.id === task.id) : fresh.shift()]),
  );
  return {
    ...saved,
    check_command: now.check_command,
    tasks: now.tasks.map((task) => ({
      ...(answers.get(keyOf(task)) ?? task),
      key: keyOf(task),
      title: task.title,
      details: task.details,
      depends_on: task.depends_on,
    })),
  };
}

/** The long jobs by session, and everything the user can do with the one that is open. */
export function useJob({
  now,
  sessionId,
  live,
  runTurn,
  report,
}: {
  now: RefObject<{ client: HarnassClient | null; activeSession: SessionInfo | null }>;
  sessionId: string | null;
  /** Whether this window gets the events of the open session */
  live: boolean;
  runTurn: RunTurn;
  /** Tell the user what went wrong, if the session is still open */
  report: (sessionId: string, err: unknown) => void;
}) {
  const [jobs, setJobs] = useState<Record<string, ListedJob>>({});
  /** A job was just described, and its session is not ready yet */
  const [beginning, setBeginning] = useState(false);
  const latest = useRef(jobs);
  /** Sessions whose job sends its events to this window, which are newer than any other answer */
  const heard = useRef(new Set<string>());
  /** Lists that were changed here and that the server does not have yet, with the time to save them */
  const unsaved = useRef(new Map<string, number>());
  const saving = useRef<Promise<boolean>>(Promise.resolve(true));

  const keep = useCallback((id: string, job: ListedJob | null) => {
    if (!job && !latest.current[id]) return;
    const { [id]: _before, ...others } = latest.current;
    latest.current = job ? { ...others, [id]: job } : others;
    setJobs(latest.current);
  }, []);

  const load = useCallback(
    async (id: string) => {
      try {
        const job = (await now.current.client?.getJob(id)) ?? null;
        if (!heard.current.has(id) && !unsaved.current.has(id)) keep(id, job);
      } catch (err) {
        report(id, err);
      }
    },
    [keep, now, report],
  );
  useEffect(() => {
    if (sessionId) void load(sessionId);
  }, [sessionId, load]);
  /** Load only sessions the server marked as having a job, avoiding 30 startup requests. */
  const loadNewest = useCallback(
    async (sessions: SessionInfo[]) => {
      for (const s of sessions) {
        if (s.active_kind === "job") await load(s.id);
      }
    },
    [load],
  );

  // ------------------------------------------------------------------ changing the list

  /** Save the list if it was changed. Says whether the server has it. One save waits for the other. */
  const save = useCallback(
    (id: string): Promise<boolean> => {
      window.clearTimeout(unsaved.current.get(id));
      saving.current = saving.current.then(async () => {
        const job = latest.current[id];
        if (!job || !unsaved.current.has(id)) return true;
        if (!canBeSaved(job)) return false;
        const sent = job.tasks.filter((task) => !isBlank(task));
        const inList = new Set(sent.map((task) => task.id));
        try {
          const saved = await now.current.client?.changeJob(id, {
            tasks: sent.map((t) => ({
              ...(t.id && { id: t.id }),
              title: t.title.trim(),
              details: t.details.trim(),
              depends_on: (t.depends_on ?? []).filter((needed) => inList.has(needed)),
            })),
            check_command: job.check_command.trim(),
          });
          const newest = latest.current[id];
          if (newest === job) unsaved.current.delete(id);
          if (saved && newest) keep(id, mergeSaved(newest, sent, saved));
          return true;
        } catch (err) {
          report(id, err);
          if (isOutdated(err)) {
            unsaved.current.delete(id);
            await load(id);
          }
          return false;
        }
      });
      return saving.current;
    },
    [keep, load, now, report],
  );
  const change = useCallback(
    (patch: Partial<Pick<ListedJob, "tasks" | "check_command">>) => {
      const id = now.current.activeSession?.id ?? "";
      const job = latest.current[id];
      if (!job) return;
      keep(id, { ...job, ...patch });
      window.clearTimeout(unsaved.current.get(id));
      unsaved.current.set(id, window.setTimeout(() => void save(id), SAVE_AFTER_MS));
    },
    [keep, now, save],
  );

  // ------------------------------------------------------------------ planning and working

  /** Follow a stream that works on a job, and keep what it says about it. */
  const follow = useCallback(
    async (
      begun: ListedJob,
      onEvent: (ev: SseEvent) => void,
      stream: (onEvent: (ev: SseEvent) => void) => Promise<void>,
    ) => {
      const id = begun.session_id;
      heard.current.add(id);
      keep(id, begun);
      try {
        await stream((ev) => {
          if (ev.type === "job") keep(id, ev.data);
          onEvent(ev);
        });
      } finally {
        heard.current.delete(id);
      }
    },
    [keep],
  );
  const make = useCallback(
    async (goal: string) => {
      setBeginning(true);
      const problem = await runTurn(newQuestion(goal), ({ api, session, contextLength, signal, onEvent }) => {
        const now = new Date().toISOString();
        const begun: ListedJob = {
          id: "", session_id: session.id, goal, status: "planning", tasks: [], check_command: "", note: "", most_tries: MAX_TRIES,
          can_undo: false, free_order: false, worked_seconds: 0, created_at: now, updated_at: now,
        };
        const body = { goal, engine_context_length: contextLength };
        setBeginning(false);
        return follow(begun, onEvent, (listen) => api.makeJob(session.id, body, listen, signal));
      });
      setBeginning(false);
      return problem;
    },
    [follow, runTurn],
  );
  /** Start, go on, or try a failed task again. */
  const run = useCallback(async () => {
    const session = now.current.activeSession;
    if (!session || !(await save(session.id))) return;
    // Saving takes a moment, in which another chat with a job of its own can be opened
    await runTurn(null, async ({ api, contextLength, signal, onEvent }) => {
      const job = latest.current[session.id];
      if (!job) return;
      const updated_at = new Date().toISOString();
      const begun: ListedJob = { ...job, status: "running", note: "", can_undo: false, updated_at };
      const body = { engine_context_length: contextLength };
      await follow(begun, onEvent, (listen) => api.runJob(session.id, body, listen, signal));
    }, session);
  }, [follow, now, runTurn, save]);

  // ------------------------------------------------------------------ everything else

  /** Do something with the job of the open session, after the list is saved. */
  const act = useCallback(
    async <T,>(work: (api: HarnassClient, id: string) => Promise<T>): Promise<T> => {
      const { client: api, activeSession } = now.current;
      if (!api || !activeSession) throw new Error("No session is open.");
      await save(activeSession.id);
      try {
        return await work(api, activeSession.id);
      } catch (err) {
        if (isOutdated(err)) await load(activeSession.id);
        throw err;
      }
    },
    [load, now, save],
  );
  const takeOver = useCallback(
    (done: WentBack) => {
      keep(done.job.session_id, done.job);
      return done;
    },
    [keep],
  );
  /** Leave a task out. */
  const leaveOut = useCallback(
    (taskId: string) =>
      act(async (api, id) => {
        const job = await api.skipJobTask(id, taskId);
        keep(id, job);
        return job;
      }),
    [act, keep],
  );
  /** Leave a task out and go on with the next one. */
  const skip = useCallback(
    async (taskId: string) => {
      const { status } = await leaveOut(taskId);
      if (status !== "done") await run();
    },
    [leaveOut, run],
  );
  const previewBack = useCallback((taskId: string) => act((api, id) => api.previewJobBack(id, taskId)), [act]);
  const goBack = useCallback(
    (taskId: string) => act(async (api, id) => takeOver(await api.goBackInJob(id, taskId))),
    [act, takeOver],
  );
  const undoBack = useCallback(
    () => act(async (api, id) => takeOver(await api.undoJobBack(id))),
    [act, takeOver],
  );
  const remove = useCallback(
    () =>
      act(async (api, id) => {
        await api.deleteJob(id);
        keep(id, null);
      }),
    [act, keep],
  );

  // Said to be at work, but its events do not come here: the server is still pausing it after
  // this window closed the stream, or another window runs it
  const current = (sessionId && jobs[sessionId]) || null;
  const unheard = !live && (current?.status === "planning" || current?.status === "running");
  useEffect(() => {
    if (!unheard || !sessionId) return;
    const timer = window.setInterval(() => void load(sessionId), 700);
    return () => window.clearInterval(timer);
  }, [unheard, sessionId, load]);

  /** How far each job came, such as "2 of 8", while it runs or waits */
  const progress = useMemo(() => {
    const shown: Record<string, string> = {};
    for (const [id, job] of Object.entries(jobs)) {
      if (job.status === "planning" || job.status === "done" || countOf(job) === 0) continue;
      shown[id] = `${job.tasks.filter(isFinished).length} of ${countOf(job)}`;
    }
    return shown;
  }, [jobs]);

  return {
    current, progress, beginning: beginning && live,
    load, loadNewest, change, save, make, run, skip, leaveOut, previewBack, goBack, undoBack, remove,
  };
}
