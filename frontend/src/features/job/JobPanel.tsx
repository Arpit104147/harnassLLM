import { type ReactNode, useEffect, useState } from "react";
import { Field } from "../../components/Field";
import type { Harness } from "../../state/useHarness";
import { type ListedJob, type ListedTask, canBeSaved, countOf, isBegun, isBlank, isFinished } from "../../state/useJob";
import { formatWorked } from "../../utils/describe";
import { GoBackDialog } from "./GoBackDialog";
import { TaskList } from "./TaskList";
import { withoutIt } from "./waiting";

const count = (n: number, one: string) => `${n} ${one}${n === 1 ? "" : "s"}`;

/** Seconds of work so far. Goes on while the job runs. */
function useWorked(job: ListedJob): number {
  const running = job.status === "running";
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!running) return;
    const tick = () => setNow(Date.now());
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [running]);
  const since = running ? Math.max(0, (now - new Date(job.updated_at).getTime()) / 1000) : 0;
  return job.worked_seconds + since;
}

/** One sentence with what can be done about it. */
function Notice({ children, buttons }: { children: ReactNode; buttons: ReactNode }) {
  return (
    <div className="job-notice">
      <span>{children}</span>
      {buttons}
    </div>
  );
}

function Progress({ job }: { job: ListedJob }) {
  const worked = useWorked(job);
  const all = countOf(job);
  const finished = job.tasks.filter(isFinished).length;
  if (job.status === "done") {
    const skipped = job.tasks.filter((t) => t.status === "skipped").length;
    const left = skipped ? `, ${skipped} skipped,` : "";
    return (
      <strong>
        {count(all - skipped, "task")} done{left} in {formatWorked(worked)}
      </strong>
    );
  }
  return (
    <div>
      <div className="field-row">
        <strong>
          {finished} of {all}
        </strong>
        {job.status === "paused" && <span className="muted">Paused</span>}
        <span className="grow" />
        <span className="muted">{formatWorked(worked)}</span>
      </div>
      <div
        className="progress-track"
        role="progressbar"
        aria-label="Finished tasks"
        aria-valuemin={0}
        aria-valuemax={all}
        aria-valuenow={finished}
      >
        <div className="progress-fill" style={{ width: `${(finished / all) * 100}%` }} />
      </div>
    </div>
  );
}

function RemoveList({ onRemove }: { onRemove: () => void }) {
  const [asking, setAsking] = useState(false);
  if (!asking) {
    return (
      <button type="button" className="btn plain remove-list" onClick={() => setAsking(true)}>
        Remove the list
      </button>
    );
  }
  return (
    <Notice
      buttons={
        <>
          <button type="button" className="btn small" autoFocus onClick={() => setAsking(false)}>
            Keep it
          </button>
          <button type="button" className="btn small" onClick={onRemove}>
            Remove
          </button>
        </>
      }
    >
      Remove the list? The files stay as they are.
    </Notice>
  );
}

/** The tasks of a long job: a list to check before it starts, then how far it came. */
export function JobPanel({ h }: { h: Harness }) {
  const { current: job, change, save, run, skip, leaveOut, previewBack, goBack, undoBack, remove } = h.job;
  const [back, setBack] = useState<ListedTask | null>(null);
  /** What the server said about the last going back */
  const [went, setWent] = useState<{ job: string; text: string; note: string } | null>(null);
  const [pausing, setPausing] = useState(false);
  const running = job?.status === "running";
  /** The model answers a normal message, and the job has to wait for that */
  const answering = h.live !== null && !running;
  useEffect(() => setPausing(false), [running]);

  if (!job && !h.job.beginning) {
    return (
      <p className="hint">
        For a big piece of work, switch on Long job at the message box and describe all of it. The app splits it
        into small tasks, gives them to the model one by one and checks each result.
      </p>
    );
  }
  if (!job || job.status === "planning") {
    return (
      <div role="status">
        <div className="field-row">
          <span className="spinner" aria-hidden="true" />
          <strong>Writing the task list</strong>
        </div>
        <p className="hint">The model looks at the project first. It changes nothing.</p>
      </div>
    );
  }

  const said = (err: unknown) => h.setBanner(err instanceof Error ? err.message : String(err));
  const attempt = (work: Promise<unknown>) => void work.catch(said);
  const changeable = !running && job.status !== "done";
  const asksFirst = h.terminalMode === "advanced";
  const onlyReads = h.terminalMode === "basic";
  const lastResult = went?.job === job.id ? went : null;
  const tasks = countOf(job);
  const ready = job.status === "ready" || (job.status === "paused" && !isBegun(job));
  // When all is done, the first sentence says no more than the line at the top
  const note = job.status === "done" ? job.note.replace(/^(All|\d+ of \d+) tasks are done[^.]*\.\s*/, "") : job.note;
  const main = { running: pausing ? "Pausing" : "Pause", paused: "Continue", failed: "Try again" };
  const failed = job.tasks.flatMap((t, index) => (t.status === "failed" ? [{ id: t.id, number: index + 1 }] : []));
  const skipping = job.status === "failed" && failed.length > 0 ? withoutIt(failed[0], job.tasks) : "";
  const nothingToDo = job.tasks.every((t) => isFinished(t) || isBlank(t));
  const act = () => {
    if (!running) return attempt(run());
    setPausing(true);
    void h.stop();
  };

  return (
    <>
      {ready ? (
        <p className="hint">
          {tasks > 0
            ? `${count(tasks, "task")}. Change what you like, then press Start.`
            : "Add the tasks, then press Start."}
        </p>
      ) : (
        <Progress job={job} />
      )}
      {job.can_undo && (
        <Notice
          buttons={
            <button
              type="button"
              className="btn small"
              disabled={answering}
              onClick={() =>
                attempt(undoBack().then((done) => setWent({ job: job.id, text: "", note: done.note })))
              }
            >
              Undo
            </button>
          }
        >
          {lastResult?.text || "You went back. The files are as they were then."}
        </Notice>
      )}
      {lastResult?.note && <p className="hint">{lastResult.note}</p>}

      <div className="job-list" onBlur={() => void save(job.session_id)}>
        <TaskList
          tasks={job.tasks}
          mostTries={job.most_tries}
          waitsForUser={Boolean(h.live?.permissionPrompt)}
          freeOrder={job.free_order}
          onChange={changeable ? (next) => change({ tasks: next }) : undefined}
          onSkip={changeable ? (task) => leaveOut(task.id).catch(said) : undefined}
          onGoBack={running || answering ? undefined : setBack}
        />
        {changeable && (
          <Field label="Check after each task with" hint="Runs after every task. Leave it empty for no tests.">
            <input
              className="input-line mono"
              spellCheck={false}
              value={job.check_command}
              onChange={(e) => change({ check_command: e.target.value })}
            />
          </Field>
        )}
      </div>
      {job.status === "done" && note && <p className="hint">{note}</p>}
      {!running && <RemoveList onRemove={() => attempt(remove())} />}

      {job.status !== "done" && (
        <div className="job-foot">
          {note && <p role="status">{note}</p>}
          {skipping && <p className="hint">If you skip task {failed[0].number}, {skipping}.</p>}
          {!canBeSaved(job) && <p className="warn-text">Every task needs a title.</p>}
          {(asksFirst || onlyReads) && (
            <Notice
              buttons={
                <button
                  type="button"
                  className="btn small"
                  onClick={() => void h.updateSession({ terminal_mode: "accept_edits" })}
                >
                  Accept edits
                </button>
              }
            >
              {asksFirst
                ? "The job will wait for you at every change."
                : "The model may only read and test here, so it cannot do the tasks."}
            </Notice>
          )}
          <div className="field-row">
            <button
              type="button"
              className={`btn wide ${running ? "" : "primary"}`}
              disabled={running ? pausing : answering || onlyReads || nothingToDo || !canBeSaved(job)}
              // The second half of a double click on Start would pause the job again
              onClick={(e) => e.detail < 2 && act()}
            >
              {ready ? "Start" : main[job.status as keyof typeof main]}
            </button>
            {job.status === "failed" && failed.length > 0 && (
              <button
                type="button"
                className="btn wide"
                disabled={answering}
                onClick={() => attempt(skip(failed[0].id))}
              >
                {failed.length > 1 ? `Skip task ${failed[0].number}` : "Skip this task"}
              </button>
            )}
          </div>
        </div>
      )}

      {back && (
        <GoBackDialog
          task={back}
          preview={previewBack}
          onClose={() => setBack(null)}
          onGoBack={async (id) => {
            const done = await goBack(id);
            const parts = [
              done.restored.length && `${count(done.restored.length, "file")} changed back`,
              done.deleted.length && `${count(done.deleted.length, "file")} removed`,
            ].filter(Boolean);
            setWent({ job: job.id, text: parts.length ? `You went back: ${parts.join(", ")}.` : "", note: done.note });
          }}
        />
      )}
    </>
  );
}
