import { editOf, toolName, toolTarget } from "../utils/describe";
import type { ToolItem, TurnPart } from "./timeline";

/** `told` is what only the model says, `unseen` what neither the app nor the model speaks for */
export type TaskState = "done" | "told" | "active" | "open" | "unseen";
export interface TaskItem {
  text: string;
  state: TaskState;
}

/** The tasks that the app gave the model with a message. They stand in its note, one per line. */
export function tasksFromNote(note: string): string[] {
  const block = note.match(/^\[TASKS\]\n((?:\d+\. .*(?:\n|$))+)/m);
  return block ? block[1].trim().split("\n").map((line) => line.replace(/^\d+\.\s*/, "")) : [];
}

const DONE_RE = /^[ \t>*_-]*Done:?[ \t]*#?(\d+)[.*_ \t]*$/gim;
/** "Done: 2" is a sign for the app, so nobody has to read it. */
export const withoutTicks = (text: string) => text.replace(DONE_RE, "").replace(/\n{3,}/g, "\n\n");

const SAYS_LITTLE = new Set(
  "the and for with add make write update fix change create new file this that them then also into from some all our your page code put use one now please it".split(" "),
);
const stem = (word: string) => word.replace(/(?:ing|ed|es|s)$/, "") || word;
const words = (text: string) =>
  new Set((text.toLowerCase().match(/[a-z][a-z0-9]{2,}/g) ?? []).filter((w) => !SAYS_LITTLE.has(w)).map(stem));

/** Words for a kind of work say more than the name of what it is done to */
const KINDS = new Set(["test", "readme", "doc", "docker", "dockerfile", "deploy", "commit", "push", "migration", "css", "changelog"]);

const works = (item: ToolItem) => ["edit", "run"].includes(toolName(item)) && item.result?.ok !== false;

/** Which task a step belongs to: the one with most of its words in the file, the command or what was written. */
function taskOf(item: ToolItem, tasks: Set<string>[], from: number): number | null {
  const said = words(`${toolTarget(item)} ${String(item.call.arguments?.new ?? "").slice(0, 400)}`);
  let best: number | null = null;
  let most = 0;
  tasks.forEach((task, idx) => {
    const found = [...task].reduce((sum, w) => sum + (said.has(w) ? (KINDS.has(w) ? 2 : 1) : 0), 0);
    if (found > most || (found === most && found > 0 && best !== null && best < from && idx >= from)) {
      best = idx;
      most = found;
    }
  });
  return best;
}

/** Tick off the given tasks by what was really done, and by what the model said about them. */
function tickOff(given: string[], parts: TurnPart[], live: boolean): TaskItem[] {
  const about = given.map(words);
  const done = new Set<number>();
  const touched = new Set<number>();
  let current = 0;
  const go = (to: number) => {
    if (to > current && touched.has(current)) done.add(current);
    current = to;
  };
  let last = "";
  for (const part of parts) {
    if (part.kind === "text") {
      last = part.text;
      for (const tick of part.text.matchAll(DONE_RE)) {
        const number = Number(tick[1]) - 1;
        if (number >= given.length) continue;
        done.add(number);
        if (number === current) while (done.has(current) && current < given.length - 1) current += 1;
      }
    }
    if (part.kind !== "tools") continue;
    for (const item of part.items.filter(works)) {
      const at = taskOf(item, about, current);
      if (at !== null) go(at);
      touched.add(current);
    }
  }
  return given.map((text, idx) => {
    if (done.has(idx)) return { text, state: "done" };
    if (live) return { text, state: idx === current ? "active" : touched.has(idx) ? "done" : "open" };
    // In its last words a model often goes through the tasks once more
    const told = last.split(/[\n.!?;]+/).some((line) => {
      const said = words(line);
      const same = [...about[idx]].filter((w) => said.has(w)).length;
      return same > 0 && same >= about[idx].size / 2 && /✓|✅|\b(?:done|finished|added|updated|wrote|written|fixed|created|removed|changed)\b/i.test(line)
        && !/\b(?:not|missing|could ?n.t|skipped|failed)\b/i.test(line);
    });
    return { text, state: touched.has(idx) ? "done" : told ? "told" : "unseen" };
  });
}

/** A numbered plan of the model, written before its first step. */
function planOf(parts: TurnPart[]): string[] {
  const first = parts.findIndex((p) => p.kind === "tools");
  if (first < 0) return [];
  const said = parts.slice(0, first).map((p) => (p.kind === "text" ? p.text : "")).join("\n");
  const found = [...said.matchAll(/^\s*(\d+)[.)]\s+(.{3,160})$/gm)];
  const inOrder = found.length >= 3 && found.length <= 12 && found.every((m, idx) => Number(m[1]) === idx + 1);
  return inOrder ? found.map((m) => m[2].replace(/[*_`]/g, "").replace(/[:.]\s*$/, "").slice(0, 90)) : [];
}

const fileName = (path: string) => path.split("/").pop() ?? path;

/** For a single task, the way of the work: look, change, check. */
function wayOfWork(parts: TurnPart[], live: boolean): TaskItem[] {
  const items = parts.flatMap((p) => (p.kind === "tools" ? p.items : []));
  const edits = items.filter((i) => toolName(i) === "edit" && i.result?.ok !== false);
  if (edits.length === 0) return [];
  const files = [...new Set(edits.map((i) => fileName(toolTarget(i))))].filter(Boolean);
  const lastEdit = items.lastIndexOf(edits[edits.length - 1]);
  const checked = items.slice(lastEdit + 1).some((i) => toolName(i) === "run");
  const added = edits.reduce((sum, i) => sum + editOf(i).added, 0);
  const what = files.length > 3 ? `${files.length} files` : files.join(", ");
  const looked = items.slice(0, items.indexOf(edits[0])).some((i) => toolName(i) !== "edit");
  return [
    ...(looked ? [{ text: "Look at the project", state: "done" as const }] : []),
    { text: `Change ${what}${added ? ` (+${added} lines)` : ""}`, state: live && !checked ? "active" : "done" },
    { text: "Check that it works", state: checked ? (live ? "active" : "done") : live ? "open" : "unseen" },
  ];
}

/** The task list of an answer: the user's tasks, else the plan of the model, else the way of the work. */
export function taskList(given: string[], parts: TurnPart[], live: boolean): TaskItem[] {
  if (given.length > 1) return tickOff(given, parts, live);
  const plan = planOf(parts);
  return plan.length ? tickOff(plan, parts, live) : wayOfWork(parts, live);
}
