import { type ComponentProps, useEffect, useLayoutEffect, useRef } from "react";
import { ArrowDown, ArrowUp, Ban, Check, Circle, Minus, Plus, X } from "lucide-react";
import type { JobTask } from "../../api/client";
import { MAX_TRIES } from "../../state/timeline";
import { type ListedTask, isBlank, isFinished, newTask } from "../../state/useJob";
import { DeleteButton } from "../sidebar/SessionRow";

const MOST_TASKS = 20;
const SIGNS = {
  open: [Circle, "Open"],
  done: [Check, "Done"],
  failed: [X, "Failed"],
  skipped: [Minus, "Skipped"],
  blocked: [Ban, "Blocked"],
} as const;

/** "Waits for task 2", or "Waits for tasks 1 and 3", by their places in the list */
function afterWhich(task: ListedTask, tasks: ListedTask[]): string {
  const numbers = (task.depends_on ?? []).map((id) => tasks.findIndex((t) => t.id === id) + 1).filter((n) => n > 0);
  if (!numbers.length) return "";
  numbers.sort((a, b) => a - b);
  const last = numbers.pop();
  return numbers.length ? `Waits for tasks ${numbers.join(", ")} and ${last}` : `Waits for task ${last}`;
}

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

/**
 * The tasks in their order. Those that are not finished can be changed, if `onChange` is given,
 * and stay below the finished ones.
 */
export function TaskList({
  tasks,
  mostTries = MAX_TRIES,
  waitsForUser,
  onChange,
  onGoBack,
}: {
  tasks: ListedTask[];
  /** As the level of checks allows */
  mostTries?: number;
  /** The running task has asked for a permission */
  waitsForUser: boolean;
  onChange?: (tasks: ListedTask[]) => void;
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
  const remove = (index: number) =>
    change(tasks.filter((_, i) => i !== index), Math.min(index, tasks.length - 2), "title");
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
          return (
            <li key={task.key ?? task.id} className={`task ${task.status}`}>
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
                  !isFinished(task) && afterWhich(task, tasks) && <p>{afterWhich(task, tasks)}</p>
                )}
                {task.result && <p>{task.result}</p>}
                {task.check && <p>{task.check}</p>}
              </div>
              <div className="task-buttons">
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
