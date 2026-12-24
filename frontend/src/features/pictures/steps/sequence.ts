import type { Step } from "./types";

export type SequenceKind = "stack" | "queue" | "list";
export interface SequenceAction {
  add: boolean;
  /** Missing when a stack or queue gives out its next value */
  value?: string;
}

export type SequenceStep = Step<{ items: string[]; mark: number | null }>;

export function sequenceSteps(kind: SequenceKind, start: string[], actions: SequenceAction[]): SequenceStep[] {
  let items = [...start];
  const first = {
    stack: "A stack: the last one in is the first one out.",
    queue: "A queue: the first one in is the first one out.",
    list: "A list: its values in order.",
  };
  const steps: SequenceStep[] = [{ items, mark: null, say: actions.length ? first[kind] : "" }];
  for (const { add, value } of actions) {
    if (add) {
      items = [...items, value!];
      const where = { stack: "on top", queue: "at the back", list: "at the end" }[kind];
      const verb = kind === "stack" ? "Push" : "Add";
      steps.push({ items, mark: items.length - 1, say: `${verb} ${value} ${where}.` });
      continue;
    }
    const at = kind === "stack" ? items.length - 1 : kind === "queue" ? 0 : items.indexOf(value!);
    if (at < 0 || !items.length) {
      const say = items.length ? `${value} is not in the list.` : `The ${kind} is empty, so nothing comes out.`;
      steps.push({ items, mark: null, say });
      continue;
    }
    const gone = items[at];
    const say = {
      stack: `Pop: ${gone} leaves from the top.`,
      queue: `Take ${gone} from the front.`,
      list: `Remove ${gone}.`,
    }[kind];
    items = items.filter((_, i) => i !== at);
    steps.push({ items, mark: null, say });
  }
  return steps;
}
