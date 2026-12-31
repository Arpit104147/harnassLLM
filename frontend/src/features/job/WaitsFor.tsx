import { useState } from "react";
import { type ListedTask, isBlank, isFinished } from "../../state/useJob";
import { waitsOn } from "./waiting";

/** The tasks that `task` can wait for, and those it waits for already. A task that was just added has no ID yet. */
export const couldWaitFor = (task: ListedTask, tasks: ListedTask[]) =>
  tasks.filter((t) => t !== task && t.id && !isBlank(t) && (!isFinished(t) || task.depends_on?.includes(t.id)));

/** One box for each other task: ticked when this one waits for it. A circle is refused with the reason. */
export function WaitsFor({
  id,
  task,
  tasks,
  freeOrder,
  onChange,
  onClose,
}: {
  id: string;
  task: ListedTask;
  tasks: ListedTask[];
  /** Nothing is set, and still a task goes on when the one before it failed */
  freeOrder?: boolean;
  onChange: (dependsOn: string[]) => void;
  onClose: () => void;
}) {
  const [refused, setRefused] = useState("");
  const needs = task.depends_on ?? [];
  const number = (t: ListedTask) => tasks.indexOf(t) + 1;
  const oneByOne = !freeOrder && !tasks.some((t) => t.depends_on?.length);
  const toggle = (other: ListedTask) => {
    if (needs.includes(other.id)) onChange(needs.filter((need) => need !== other.id));
    else if (waitsOn(other, task, tasks)) {
      const [one, two] = [number(task), number(other)];
      return setRefused(`Task ${two} waits for task ${one} already. If task ${one} waited for it too, neither could start.`);
    } else onChange([...needs, other.id]);
    setRefused("");
  };
  return (
    <fieldset
      id={id}
      className="waits-for"
      onKeyDown={(e) => {
        if (e.key !== "Escape") return;
        e.stopPropagation();
        onClose();
      }}
    >
      <legend>Task {number(task)} waits for</legend>
      {couldWaitFor(task, tasks).map((other) => {
        const circle = !needs.includes(other.id) && waitsOn(other, task, tasks);
        return (
          <label key={other.id} className={circle ? "circle" : undefined}>
            <input
              type="checkbox"
              className="ui-checkbox"
              checked={needs.includes(other.id)}
              aria-disabled={circle || undefined}
              onChange={() => toggle(other)}
            />
            <span>
              {number(other)}. {other.title.trim() || "No title yet"}
              {isFinished(other) && ` (${other.status})`}
              {circle && " (waits for this one)"}
            </span>
          </label>
        );
      })}
      <p role="status">{refused}</p>
      <p>
        {oneByOne
          ? "Nothing is set for any task, so they go one after the other."
          : "It starts when all of them are done or skipped. A task that waits for nothing goes on even if another one fails."}
      </p>
    </fieldset>
  );
}
