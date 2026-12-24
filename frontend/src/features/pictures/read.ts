/**
 * Read the text of a `picture` block. Models write it loosely, so any order, commas or spaces,
 * bullets and capital letters are fine. What cannot be read gives `null`, never an error.
 */
import { VARIABLES, parseFormula, type Formula } from "./formula";
import type { Edge, Graph, Search } from "./steps/graph";
import type { SequenceAction, SequenceKind } from "./steps/sequence";
import type { SortMethod } from "./steps/sort";
import type { TreeAction } from "./steps/tree";

export interface Slider {
  name: string;
  from: number;
  to: number;
}
export interface FlowEdge {
  from: number;
  to: number;
  label: string;
}

export type Picture =
  | { kind: "tree"; values: number[]; action?: TreeAction }
  | { kind: "sort"; values: number[]; by?: SortMethod }
  | { kind: "sequence"; type: SequenceKind; values: string[]; actions: SequenceAction[] }
  | { kind: "graph"; graph: Graph; start: string; end?: string; show?: Search }
  | { kind: "flow"; boxes: string[]; edges: FlowEdge[] }
  | { kind: "timeline"; events: { when: string; what: string }[] }
  | { kind: "function"; text: string; run: Formula; x: [number, number]; sliders: Slider[] }
  | { kind: "chart"; type: "bar" | "line"; title: string; bars: { label: string; value: number }[] };

type Fields = Record<string, string>;

const BULLET_RE = /^\s*(?:[-*•]\s+|\d{1,2}[.)]\s+)?/;
const KIND_RE = /(?:^|\n)[^\S\n]*(?:[-*•]\s+)?kind\s*[:=]\s*([a-z][a-z -]*?)[^\S\n]*(?=\n|$|[,;]|\s\w+\s*[:=])/i;
const NUMBER_RE = /^-?(?:\d+(?:\.\d+)?|\.\d+)$/;

export function readPicture(source: string, question?: string): Picture | null {
  if (source.length > 4_000) return null;
  const named = KIND_RE.exec(source);
  if (!named) return null;
  const name = named[1].toLowerCase().trim();
  const rest = source.slice(0, named.index) + "\n" + source.slice(named.index + named[0].length);
  const lines = rest
    .split("\n")
    .map((line) => line.replace(BULLET_RE, "").trim().replace(/^[,;]\s*/, ""))
    .filter((line) => line && !line.startsWith("#"));

  let picture: Picture | null = null;
  const sorting = /^(bubble|insertion|selection|merge|quick)[ -]?sort$/.exec(name);
  if (sorting || name === "sort" || name === "sorting") {
    picture = readSort(fields(lines, ["values", "by", "method", "algorithm"]), sorting?.[1]);
  } else if (["tree", "bst", "binary tree", "binary search tree"].includes(name)) {
    picture = readTree(fields(lines, ["values", "insert", "find", "search", "walk", "traverse", "traversal"]));
  } else if (["stack", "queue", "list", "linked list", "array"].includes(name)) {
    const type = name === "stack" || name === "queue" ? name : "list";
    picture = readSequence(type, lines);
  } else if (name === "graph") {
    picture = readGraph(fields(lines, ["edges", "directed", "start", "end", "show"]));
  } else if (["flow", "flowchart", "flow chart"].includes(name)) {
    picture = readFlow(lines);
  } else if (name === "timeline") {
    picture = readTimeline(lines);
  } else if (["function", "plot"].includes(name)) {
    picture = readFunction(lines);
  } else {
    const chart = /^(bar|line)?[ -]?chart$|^(bar|line)$/.exec(name);
    if (chart) picture = readChart(lines, chart[1] ?? chart[2]);
  }
  if (!picture) return null;
  return isCopiedExample(picture, question) ? null : picture;
}

/** The fields of a kind, also when several of them stand on one line. */
function fields(lines: string[], keys: string[]): Fields {
  const found: Fields = {};
  const start = new RegExp(`(?:^|[\\s,;]+)(${keys.join("|")})\\s*[:=]`, "gi");
  let last = "";
  for (const line of lines) {
    const marks = [...line.matchAll(start)];
    // A line without a name goes on with the field before, such as more edges
    const head = line.slice(0, marks[0]?.index ?? line.length).trim();
    if (head && last) found[last] += `, ${head}`;
    marks.forEach((mark, i) => {
      last = mark[1].toLowerCase();
      const value = line.slice(mark.index + mark[0].length, marks[i + 1]?.index).trim();
      found[last] = value.replace(/[,;]$/, "");
    });
  }
  return found;
}

const words = (text = "") => text.replace(/[[\](){}]/g, " ").split(/[\s,;]+/).filter(Boolean);

function numbers(text: string | undefined, most: number): number[] | null {
  const parts = words(text);
  if (!parts.length || parts.length > most || !parts.every((p) => NUMBER_RE.test(p))) return null;
  return parts.map(Number);
}

function readTree(found: Fields): Picture | null {
  const values = numbers(found.values, 31);
  if (!values) return null;
  const wanted = found.insert ?? found.find ?? found.search;
  const walked = found.walk ?? found.traverse ?? found.traversal;
  let action: TreeAction | undefined;
  if (wanted) {
    const value = numbers(wanted, 1)?.[0];
    if (value === undefined) return null;
    action = found.insert !== undefined ? { insert: value } : { find: value };
  } else if (walked) {
    const walk = /^(in|pre|post|level)/i.exec(walked)?.[1].toLowerCase();
    if (!walk) return null;
    action = { walk: walk as "in" };
  }
  return { kind: "tree", values, action };
}

function readSort(found: Fields, named: string | undefined): Picture | null {
  const values = numbers(found.values, 12);
  if (!values) return null;
  const said = named ?? found.by ?? found.method ?? found.algorithm;
  const by = /bubble|insertion|selection|merge|quick/i.exec(said ?? "")?.[0].toLowerCase();
  if (said && !by) return null;
  return { kind: "sort", values, by: by as SortMethod | undefined };
}

/** Values with commas may have spaces inside, without commas the spaces part them. */
function labels(text = ""): string[] {
  const inner = text.trim().replace(/^\[|\]$/g, "").trim();
  if (/^(?:none|empty|-)$/i.test(inner)) return [];
  return inner.split(inner.includes(",") ? "," : /\s+/).map((p) => p.trim()).filter(Boolean);
}

const SEQ_VERB_RE = /^(push|add|enqueue|append|insert|pop|take|dequeue|remove|delete)\b\s*[:=]?\s*(.*)$/i;

function readSequence(type: SequenceKind, lines: string[]): Picture | null {
  const directVerbs = lines.filter((l) => !/^(?:values|do|actions?)\s*[:=]/i.test(l) && SEQ_VERB_RE.test(l));
  const nonVerbLines = lines.filter((l) => !directVerbs.includes(l));
  const found = fields(nonVerbLines, ["values", "do", "action", "actions"]);
  const values = labels(found.values);
  const actions: SequenceAction[] = [];
  let canRepeatAdd = false;
  const todo = [found.do ?? found.action ?? found.actions ?? "", ...directVerbs].filter(Boolean).join(", ");
  for (const part of todo.split(/[,;]|\||\bthen\b/i).map((p) => p.trim()).filter(Boolean)) {
    const match = SEQ_VERB_RE.exec(part);
    if (!match) {
      if (canRepeatAdd && part && !/\s/.test(part)) {
        actions.push({ add: true, value: part });
        continue;
      }
      return null;
    }
    const add = /^(push|add|enqueue|append|insert)$/i.test(match[1]);
    const value = match[2].trim() || undefined;
    if ((add || type === "list") && !value) return null;
    canRepeatAdd = add;
    actions.push({ add, value: add || type === "list" ? value : undefined });
  }
  const all = [...values, ...actions.map((a) => a.value ?? "")];
  if (values.length + actions.length === 0 || values.length > 12 || actions.length > 12) return null;
  if (all.some((v) => v.length > 12)) return null;
  return { kind: "sequence", type, values, actions };
}

const EDGE_RE = /^(\w{1,6})\s*(->|→|--|-|—|\s)\s*(\w{1,6})(?:\s*[:=(]?\s*(\d+(?:\.\d+)?)\)?)?$/;

function readGraph(found: Fields): Picture | null {
  const edges: Edge[] = [];
  let arrows = false;
  for (const part of (found.edges ?? "").split(/[,;]/).map((p) => p.trim()).filter(Boolean)) {
    const match = EDGE_RE.exec(part);
    if (!match) return null;
    const [, from, sign, to, weight] = match;
    arrows ||= sign === "->" || sign === "→";
    edges.push({ from, to, weight: weight === undefined ? undefined : Number(weight) });
  }
  const nodes = [...new Set(edges.flatMap((e) => [e.from, e.to]))];
  if (!edges.length || nodes.length > 14 || edges.length > 40) return null;
  const directed = found.directed ? /^(y|true)/i.test(found.directed) : arrows;
  const node = (name = "") => nodes.find((n) => n.toLowerCase() === name.trim().toLowerCase());
  const show = /^(breadth|bfs|depth|dfs|shortest|dijkstra)/i.exec(found.show ?? "")?.[1].toLowerCase();
  if (found.show && !show) return null;
  const search = show && ({ bfs: "breadth", dfs: "depth", dijkstra: "shortest" }[show] ?? show);
  const start = found.start ? node(found.start) : nodes[0];
  const end = found.end ? node(found.end) : undefined;
  if (!start || (found.end && !end)) return null;
  return { kind: "graph", graph: { nodes, edges, directed }, start, end, show: search as Search | undefined };
}

const ARROW_RE = /\s*(?:--?\s*([^->|][^->]*?)\s*--?>|-+>\s*\|([^|]*)\||-+>|=>|→)\s*/;

function readFlow(lines: string[]): Picture | null {
  const boxes: string[] = [];
  const edges: FlowEdge[] = [];
  const box = (text: string) => {
    const at = boxes.findIndex((b) => b.toLowerCase() === text.toLowerCase());
    return at >= 0 ? at : boxes.push(text) - 1;
  };
  for (const line of lines) {
    // The split also gives back the two possible labels of every arrow
    const parts = line.split(new RegExp(ARROW_RE, "g"));
    if (parts.length < 4) return null;
    for (let i = 0; i + 3 < parts.length; i += 3) {
      const [from, to] = [parts[i].trim(), parts[i + 3].trim()];
      if (!from || !to || from.length > 60 || to.length > 60) return null;
      edges.push({ from: box(from), to: box(to), label: (parts[i + 1] ?? parts[i + 2] ?? "").trim() });
    }
  }
  if (!edges.length || boxes.length > 14 || edges.length > 24) return null;
  return { kind: "flow", boxes, edges };
}

function readTimeline(lines: string[]): Picture | null {
  const events = [];
  for (const line of lines) {
    const match = /^(.{1,30}?)\s*(?::|\s[-–—]\s)\s*(.+)$/.exec(line);
    if (!match) return null;
    if (match[1].toLowerCase() === "title") continue;
    events.push({ when: match[1], what: match[2] });
  }
  if (!events.length || events.length > 12 || events.some((e) => e.what.length > 160)) return null;
  return { kind: "timeline", events };
}

const RANGE_RE = /^\[?\s*(-?\d+(?:\.\d+)?)\s*(?:to|\.\.+|,|;|\s)\s*(-?\d+(?:\.\d+)?)\s*\]?$/i;

function range(text: string): [number, number] | null {
  const match = RANGE_RE.exec(text.trim());
  if (!match) return null;
  const [from, to] = [Number(match[1]), Number(match[2])];
  return from < to && to - from <= 1e6 ? [from, to] : null;
}

function readFunction(lines: string[]): Picture | null {
  const found = fields(lines, ["y", "f\\(x\\)", ...VARIABLES]);
  let text = found.y ?? found["f(x)"];
  // "y = x^2" alone, without a colon
  text ??= lines.map((l) => /^(?:y|f\(x\))\s*=\s*(.+)$/i.exec(l)?.[1]).find(Boolean) as string;
  if (!text) return null;
  text = text.replace(/^(?:y|f\(x\))\s*=\s*/i, "");
  const formula = parseFormula(text);
  if (!formula) return null;
  const x = found.x ? range(found.x) : ([-10, 10] as [number, number]);
  if (!x) return null;
  const sliders: Slider[] = [];
  for (const name of ["a", "b", "c"].filter((n) => formula.uses.includes(n))) {
    const limits = found[name] ? range(found[name]) : ([-5, 5] as [number, number]);
    if (!limits) return null;
    sliders.push({ name, from: limits[0], to: limits[1] });
  }
  return { kind: "function", text, run: formula.run, x, sliders };
}

function readChart(lines: string[], named?: string): Picture | null {
  if (lines.some((l) => /^(?:y|f\(x\))\s*[:=]/i.test(l))) {
    const fn = readFunction(lines.filter((l) => !/^(?:type|title)\s*[:=]/i.test(l)));
    if (fn) return fn;
  }
  let type = named ?? "bar";
  let title = "";
  const bars = [];
  for (const line of lines) {
    const match =
      /^(.{1,40}?)\s*[:=]\s*(.*)$/.exec(line) ??
      /^(.{1,40}?)\s+(-?(?:\d+(?:\.\d+)?|\.\d+)\s*(?:[%,$₹€£]|°\s*[CFcf]?)?)$/.exec(line);
    if (!match) return null;
    const [, label, rest] = match;
    if (/^type$/i.test(label)) type = /line/i.test(rest) ? "line" : "bar";
    else if (/^title$/i.test(label)) title = rest.slice(0, 80);
    else {
      const value = rest.replace(/°\s*[CFcf]?\s*$/, "").replace(/[%,$₹€£\s]/g, "");
      if (!NUMBER_RE.test(value)) return null;
      bars.push({ label, value: Number(value) });
    }
  }
  if (!bars.length || bars.length > 24) return null;
  return { kind: "chart", type: type as "bar" | "line", title, bars };
}

const sameList = (a: (number | string)[], b: (number | string)[]) =>
  a.length === b.length && a.every((v, i) => String(v).toLowerCase() === String(b[i]).toLowerCase());

/** Tell whether a small model echoed an example from the `show-it` skill instead of the user's values. */
export function isCopiedExample(picture: Picture, question?: string): boolean {
  const ask = question?.trim() ?? "";
  if (!ask || /^show (?:this|it) as a picture\.?$/i.test(ask)) return false;
  const lower = ask.toLowerCase();
  const askedNumbers = [...ask.matchAll(/-?\d+(?:\.\d+)?/g)].map((m) => Number(m[0]));
  const hasOwnNumbers = (sample: number[]) =>
    askedNumbers.length > 0 && !sample.every((n) => askedNumbers.includes(n));

  switch (picture.kind) {
    case "tree": {
      const isSample42 = sameList(picture.values, [42, 17, 68]);
      const isSample50 =
        sameList(picture.values, [50, 30, 70]) &&
        !!picture.action &&
        "insert" in picture.action &&
        picture.action.insert === 40;
      if (!isSample42 && !isSample50) return false;
      const sample = isSample42 ? [42, 17, 68] : [50, 30, 70];
      const asksTree = /\b(?:trees?|bst|binary search|root|nodes?|inorder|preorder|postorder)\b/.test(lower);
      if (!asksTree || hasOwnNumbers(sample)) return true;
      if (/\b(?:walk|travers|inorder|preorder|postorder|level[- ]order)\b/.test(lower)) {
        return !picture.action || !("walk" in picture.action);
      }
      if (/\b(?:find|search for|look up)\b/.test(lower) && askedNumbers.length > 0) {
        return !picture.action || !("find" in picture.action);
      }
      return false;
    }
    case "sort": {
      const sample = sameList(picture.values, [8, 3, 6, 1])
        ? [8, 3, 6, 1]
        : sameList(picture.values, [5, 2, 9])
          ? [5, 2, 9]
          : null;
      if (!sample) return false;
      const asksSort = /\b(?:sort\w*|bubble|insertion|selection|merge|quick)\b/.test(lower);
      return !asksSort || hasOwnNumbers(sample);
    }
    case "sequence": {
      const touched = [...picture.values, ...picture.actions.map((a) => a.value ?? "")].filter(Boolean);
      const isSample10 = sameList(touched, ["10", "20"]) || sameList(touched, ["10", "20", "30"]);
      const isSampleXY = sameList(touched, ["X", "Y"]) || sameList(touched, ["X", "Y", "Z"]);
      const isSampleAB =
        sameList(picture.values, ["A", "B"]) &&
        picture.actions.length === 2 &&
        picture.actions[0].add &&
        picture.actions[0].value === "C" &&
        !picture.actions[1].add;
      if (isSample10) {
        const asksSeq = /\b(?:stacks?|queues?|lists?|push|pop|enqueue|dequeue)\b/.test(lower);
        if (!asksSeq || hasOwnNumbers([10, 20])) return true;
        return /\b(?:push|add|enqueue)\s+(?!10\b|20\b)[a-z0-9]/i.test(ask);
      }
      if (isSampleXY) {
        return !/\b(?:push|add|enqueue|values?)\b.*\bx\b.*\by\b/i.test(ask);
      }
      if (isSampleAB) {
        return !/\ba\b.*\bb\b.*\bc\b/i.test(ask);
      }
      return false;
    }
    case "graph": {
      if (!sameList(picture.graph.nodes, ["P", "Q", "R"])) return false;
      return !/\bp\s*[-–—>]\s*q\b/i.test(ask);
    }
    case "flow": {
      const joined = picture.boxes.map((b) => b.toLowerCase());
      if (joined.includes("first step") && joined.includes("check?")) {
        return !(lower.includes("first step") && lower.includes("check"));
      }
      if (joined.includes("step 1") && joined.includes("condition?")) {
        return !(lower.includes("step 1") && lower.includes("condition"));
      }
      if (joined.includes("even?") && joined.includes("halve")) {
        return !/\b(?:even|odd|halve|divis|collatz)\b/.test(lower);
      }
      return false;
    }
    case "timeline": {
      const years = picture.events.map((e) => e.when);
      if (sameList(years, ["1969", "1989"])) return !lower.includes("1969");
      if (sameList(years, ["1947"]) && /india is free/i.test(picture.events[0].what)) {
        return !/\b(?:1947|india|independ|freedom)\b/.test(lower);
      }
      return false;
    }
    case "chart": {
      const labels = picture.bars.map((b) => b.label);
      if (sameList(labels, ["Jan", "Feb"]) && /^sample$/i.test(picture.title)) {
        return !(lower.includes("jan") && lower.includes("feb"));
      }
      if (sameList(labels, ["Mon"]) && /^sales$/i.test(picture.title) && picture.bars[0].value === 4) {
        return !/\bsales\b.*\bmon\b|\bmon\b.*\b4\b/.test(lower);
      }
      return false;
    }
    case "function":
      return false;
  }
}
