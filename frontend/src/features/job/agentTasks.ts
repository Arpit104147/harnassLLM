import type { AgentRole, AgentTaskRequest, JobTaskForAgents } from "../../api/agents";

/** A task for an agent as it stands in the panel, before the start */
export interface TaskDraft {
  id: string;
  title: string;
  /** Names with commas between them. Empty: any file */
  files: string;
  role: AgentRole;
  /** The ids of the tasks it waits for */
  waits: string[];
  /** Whether an agent gets it */
  taken: boolean;
}

/** "Title: file, folder" per line. Without a colon, the agent may change any file. */
export function readTasks(text: string): AgentTaskRequest[] {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => {
      const [title, files = ""] = line.split(/:(.*)/s, 2);
      return { title: title.trim(), files: namesIn(files) };
    });
}

const namesIn = (files: string) => files.split(",").map((f) => f.trim()).filter(Boolean);

let typed = 0;

/** The typed lines as tasks. What was chosen for a task stays with it while its line is changed or moved. */
export function draftsOfText(text: string, before: TaskDraft[]): TaskDraft[] {
  const lines = readTasks(text);
  const left = [...before];
  const sameTitle = lines.map((line) => {
    const at = left.findIndex((task) => task.title === line.title);
    return at < 0 ? undefined : left.splice(at, 1)[0];
  });
  const drafts = lines.map((line, i) => {
    // Another title in the same place is the same task, as long as no line was added or taken away
    const changed = lines.length === before.length && left.includes(before[i]) ? before[i] : undefined;
    const old = sameTitle[i] ?? changed;
    return {
      ...(old ?? { id: `typed_${++typed}`, role: "developer" as const, waits: [], taken: true }),
      title: line.title,
      files: (line.files ?? []).join(", "),
    };
  });
  return withoutGone(drafts);
}

/** The ready tasks of the long job. The first ones are taken, as many as a run may have agents. */
export function draftsOfJob(tasks: JobTaskForAgents[], most: number, before: TaskDraft[] = []): TaskDraft[] {
  const drafts = tasks.map((task, i) => {
    const old = before.find((draft) => draft.id === task.id);
    const fresh = { role: task.role ?? "developer", files: (task.files ?? []).join(", "), waits: task.depends_on ?? [], taken: i < most };
    return { ...(old ?? fresh), id: task.id, title: task.title };
  });
  return withoutGone(drafts);
}

function withoutGone(drafts: TaskDraft[]): TaskDraft[] {
  const there = new Set(drafts.map((task) => task.id));
  return drafts.map((task) => ({ ...task, waits: task.waits.filter((id) => there.has(id)) }));
}

/** Whether a task waits for another one, also through a third. */
export function waitsFor(tasks: TaskDraft[], id: string, other: string, seen = new Set<string>()): boolean {
  if (seen.has(id)) return false;
  seen.add(id);
  const waits = tasks.find((task) => task.id === id)?.waits ?? [];
  return waits.some((next) => next === other || waitsFor(tasks, next, other, seen));
}

/** What is sent for the tasks that agents get. Nobody can wait for one that was left out. */
export function requestOf(tasks: TaskDraft[]): AgentTaskRequest[] {
  const taken = tasks.filter((task) => task.taken);
  const ids = new Set(taken.map((task) => task.id));
  return taken.map(({ id, title, role, files, waits }) => ({
    id, title, role, files: namesIn(files), depends_on: waits.filter((one) => ids.has(one)),
  }));
}
