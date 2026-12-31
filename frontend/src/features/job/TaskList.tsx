import { type ComponentProps, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { ArrowDown, ArrowUp, Ban, Check, Circle, Hourglass, Minus, Plus, X } from "lucide-react";
import type { JobTask } from "../../api/client";
import { MAX_TRIES } from "../../state/timeline";
import { type ListedTask, isBlank, isFinished, newTask } from "../../state/useJob";
import { DeleteButton } from "../sidebar/SessionRow";
import { WaitsFor, couldWaitFor } from "./WaitsFor";
import { afterWhich, withoutIt } from "./waiting";

const MOST_TASKS = 20;
const SIGNS = {
  open: [Circle, "Open"],
  done: [Check, "Done"],
  failed: [X, "Failed"],
  skipped: [Minus, "Skipped"],
  blocked: [Ban, "Blocked"],
} as const;

function TaskSign({ status }: { status: JobTask["status"] }) {
  if (status === "running") {
    return (
      <span className="task-sign">
        <span className="spinner" role="img" aria-label="Running" />
      </span>
    );
  }
  const [Icon, label] = SIGNS[status];
  return (
    <span className={`task-sign ${status}`} role="img" aria-label={label} title={label}>
      <Icon size={status === "open" ? 11 : 15} />
    </span>
  );
}

/** Text that looks like a part of the page and can be changed there. It grows with its content. */
function InPlace({ value, className = "", ...props }: ComponentProps<"textarea"> & { value: string }) {
  return (
    <span className={`in-place ${className}`} data-text={value}>
      <textarea rows={1} value={value} {...props} />
    </span>
  );
}

/** For a blocked task: leave it out, after saying what that means for the tasks behind it. */
function SkipTask({ number, name, then, onSkip }: { number: number; name: string; then: string; onSkip: () => void }) {
  const [asking, setAsking] = useState<boolean | null>(null); // null: not asked yet
  if (!asking) {
    return (
      <button
        type="button"
        className="btn small"
        aria-label={`Skip this task: ${name}`}
        autoFocus={asking === false}
        onClick={() => setAsking(true)}
      >
        Skip this task
      </button>
    );
  }
  return (
    <div className="job-notice">
      <span>
        Skip task {number}? {then ? `It counts as finished then, so ${then}.` : "No other task waits for it."}
      </span>
      <button type="button" className="btn small" autoFocus onClick={() => setAsking(false)}>
        Keep it
      </button>
      <button type="button" className="btn small" onClick={onSkip}>
        Skip it
      </button>
    </div>
  );
}

/**
 * The tasks in their order. Those that are not finished can be changed, if `onChange` is given,
 * and stay below the finished ones.
 */
export function TaskList({
  tasks,
  mostTries = MAX_TRIES,
  waitsForUser,
  freeOrder,
  onChange,
  onSkip,
  onGoBack,
}: {
  tasks: ListedTask[];
  /** As the level of checks allows */
  mostTries?: number;
  /** The running task has asked for a permission */
  waitsForUser: boolean;
  /** No task says what it waits for, and still they do not wait for a failed one */
  freeOrder?: boolean;
  onChange?: (tasks: ListedTask[]) => void;
  /** Leave out a blocked task. Says when the list has it */
  onSkip?: (task: ListedTask) => Promise<unknown>;
  /** Missing while the model works, because the files may be changing */
  onGoBack?: (task: ListedTask) => void;
}) {
  const listRef = useRef<HTMLOListElement | null>(null);
  const addRef = useRef<HTMLButtonElement | null>(null);
  /** Where the focus goes after the list has changed */
  const focusNext = useRef<{ index: number; parts: string[] } | null>(null);
  useLayoutEffect(() => {
    if (!focusNext.current) return;
    const { index, parts } = focusNext.current;
    focusNext.current = null;
    const row = listRef.current?.children[index];
    const found = parts.map((p) => row?.querySelector<HTMLElement>(`[data-part="${p}"]:not(:disabled)`));
    (found.find(Boolean) ?? addRef.current)?.focus();
  });

  /** The task for which the user sets what it waits for, by its key */
  const [setting, setSetting] = useState<string | null>(null);
  const settingId = useId();

  const running = tasks.findIndex((task) => task.status === "running");
  useEffect(() => {
    listRef.current?.children[running]?.scrollIntoView?.({ block: "nearest" });
  }, [running]);

  const first = tasks.findIndex((task) => !isFinished(task));
  const change = (next: ListedTask[], index: number, ...parts: string[]) => {
    if (parts.length) focusNext.current = { index, parts };
    onChange?.(next);
  };
  const edit = (index: number, patch: Partial<ListedTask>) =>
    change(tasks.map((task, i) => (i === index ? { ...task, ...patch } : task)), index);
  const move = (index: number, by: 1 | -1) => {
    const next = [...tasks];
    next.splice(index + by, 0, ...next.splice(index, 1));
    change(next, index + by, ...(by < 0 ? ["up", "down"] : ["down", "up"]));
  };
  const remove = (index: number) => {
    const { id } = tasks[index];
    const left = tasks.filter((_, i) => i !== index);
    const freed = left.map((t) => (id && t.depends_on?.includes(id) ? { ...t, depends_on: t.depends_on.filter((d) => d !== id) } : t));
    change(freed, Math.min(index, tasks.length - 2), "title");
  };
  const skip = async (task: ListedTask, index: number) => {
    await onSkip?.(task);
    const row = listRef.current?.children[index] as HTMLElement | undefined;
    row?.focus(); // its buttons are gone
  };
  /** One empty row is enough, so a second click goes back to it. */
  const add = () => {
    const blank = tasks.findIndex(isBlank);
    if (blank < 0) change([...tasks, newTask()], tasks.length, "title");
    else listRef.current?.children[blank].querySelector("textarea")?.focus();
  };

  return (
    <>
      <ol className="tasks" ref={listRef} aria-label="Tasks">
        {tasks.map((task, index) => {
          const name = task.title.trim() || `task ${index + 1}`;
          const changeable = onChange && !isFinished(task);
          const key = task.key ?? task.id;
          const waits = afterWhich(task, tasks);
          const canWait = changeable && !isBlank(task) && couldWaitFor(task, tasks).length > 0;
          const sets = canWait && setting === key;
          return (
            <li key={key} className={`task ${task.status}`} tabIndex={-1}>
              <TaskSign status={task.status} />
              {changeable ? (
                <InPlace
                  className="task-title"
                  data-part="title"
                  aria-label={`Title of task ${index + 1}`}
                  aria-invalid={!task.title.trim() && !isBlank(task)}
                  placeholder="What is to be done?"
                  maxLength={120}
                  value={task.title}
                  onChange={(e) => edit(index, { title: e.target.value.replace(/\n/g, " ") })}
                  onKeyDown={(e) => {
                    if (e.key !== "Enter" || e.nativeEvent.isComposing) return;
                    e.preventDefault();
                    e.currentTarget.blur();
                  }}
                />
              ) : (
                <div className="task-title">{task.title}</div>
              )}
              <div className="task-notes">
                {changeable && (
                  <InPlace
                    aria-label={`Details of task ${index + 1}`}
                    placeholder="Add details"
                    maxLength={1000}
                    value={task.details}
                    onChange={(e) => edit(index, { details: e.target.value })}
                  />
                )}
                {task.status === "running" && (waitsForUser || task.tries > 1) && (
                  <p>{waitsForUser ? "Waiting for your approval" : `Try ${task.tries} of ${mostTries}`}</p>
                )}
                {task.status === "blocked" && task.blocked_reason ? (
                  <p>{task.blocked_reason}</p>
                ) : (
                  !isFinished(task) && waits && <p>{waits}</p>
                )}
                {sets && (
                  <WaitsFor
                    id={settingId}
                    task={task}
                    tasks={tasks}
                    freeOrder={freeOrder}
                    onChange={(depends_on) => edit(index, { depends_on })}
                    onClose={() => {
                      setSetting(null);
                      listRef.current?.children[index].querySelector<HTMLElement>('[data-part="waits"]')?.focus();
                    }}
                  />
                )}
                {task.status === "blocked" && changeable && onSkip && (
                  <SkipTask number={index + 1} name={name} then={withoutIt(task, tasks)} onSkip={() => void skip(task, index)} />
                )}
                {task.result && <p>{task.result}</p>}
                {task.check && <p>{task.check}</p>}
              </div>
              <div className="task-buttons">
                {canWait && (
                  <button
                    type="button"
                    className="row-action"
                    data-part="waits"
                    aria-label={`What this waits for: ${name}`}
                    aria-expanded={sets}
                    aria-controls={sets ? settingId : undefined}
                    title="What this waits for"
                    onClick={() => setSetting(sets ? null : key)}
                  >
                    <Hourglass size={13} />
                  </button>
                )}
                {changeable && (
                  <>
                    <button
                      type="button"
                      className="row-action"
                      data-part="up"
                      aria-label={`Move up ${name}`}
                      title="Move up"
                      disabled={index <= first}
                      onClick={() => move(index, -1)}
                    >
                      <ArrowUp size={14} />
                    </button>
                    <button
                      type="button"
                      className="row-action"
                      data-part="down"
                      aria-label={`Move down ${name}`}
                      title="Move down"
                      disabled={index === tasks.length - 1}
                      onClick={() => move(index, 1)}
                    >
                      <ArrowDown size={14} />
                    </button>
                    <DeleteButton what={name} onDelete={() => remove(index)} />
                  </>
                )}
                {task.save_point && (
                  <button
                    type="button"
                    className="ghost-btn"
                    aria-label={`Go back to before this: ${name}`}
                    title={onGoBack ? "Go back to before this" : "Not while the model is working"}
                    disabled={!onGoBack}
                    onClick={() => onGoBack?.(task)}
                  >
                    Go back
                  </button>
                )}
              </div>
            </li>
          );
        })}
      </ol>
      {onChange && (
        <button
          ref={addRef}
          type="button"
          className="btn plain add-task"
          disabled={tasks.length >= MOST_TASKS}
          title={tasks.length >= MOST_TASKS ? `A job has at most ${MOST_TASKS} tasks` : undefined}
          onClick={add}
        >
          <Plus size={14} />
          Add a task
        </button>
      )}
    </>
  );
}
