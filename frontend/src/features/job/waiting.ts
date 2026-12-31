import type { JobTask } from "../../api/client";
import { type ListedTask, isFinished } from "../../state/useJob";

/** "task 2", or "tasks 1, 3 and 4" */
function named(numbers: number[]): string {
  const sorted = [...numbers].sort((a, b) => a - b);
  const last = sorted.pop();
  return sorted.length ? `tasks ${sorted.join(", ")} and ${last}` : `task ${last}`;
}

const numbersOf = (ids: string[], tasks: ListedTask[], fits: (task: JobTask) => boolean) =>
  ids.map((id) => tasks.findIndex((t) => t.id === id)).filter((at) => at >= 0 && fits(tasks[at])).map((at) => at + 1);

/** "Waits for tasks 1 and 3", by their places in the list, and which of them it does without */
export function afterWhich(task: ListedTask, tasks: ListedTask[]): string {
  const needs = task.depends_on ?? [];
  const open = numbersOf(needs, tasks, (t) => !isFinished(t));
  const skipped = numbersOf(needs, tasks, (t) => t.status === "skipped");
  return [
    open.length > 0 && `Waits for ${named(open)}`,
    skipped.length > 0 && `Goes on without ${named(skipped)}, which ${skipped.length > 1 ? "were" : "was"} skipped`,
  ].filter(Boolean).join(". ");
}

/** Whether a task waits for another one, also through others */
export function waitsOn(task: ListedTask, other: ListedTask, tasks: ListedTask[]): boolean {
  const seen = new Set<string>();
  const left = [...(task.depends_on ?? [])];
  for (let id = left.pop(); id !== undefined; id = left.pop()) {
    if (id === other.id) return true;
    if (!seen.has(id)) left.push(...(tasks.find((t) => t.id === id)?.depends_on ?? []));
    seen.add(id);
  }
  return false;
}

/** What becomes of the tasks behind one that is skipped, or nothing when none waits for it */
export function withoutIt(task: { id: string }, tasks: ListedTask[]): string {
  const behind = tasks.flatMap((t, idx) => (!isFinished(t) && t.depends_on?.includes(task.id) ? [idx + 1] : []));
  return behind.length ? `${named(behind)} ${behind.length > 1 ? "go" : "goes"} on without it` : "";
}
