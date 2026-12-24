/**
 * A small model sometimes copies an example of the skill `show-it` instead of drawing what was asked.
 * Such a picture shows the wrong values, so it is left out, and the reader is told.
 */
import { type Picture, readPicture } from "./read";

type Kind = Picture["kind"];

/** The message behind the button "Show it" */
export const SHOW_IT = "Show this as a picture.";

/** What the examples of the skill show. A test compares them with the skill. */
const EXAMPLES: Record<Kind, string[]> = {
  tree: ["42", "17", "68"],
  sort: ["8", "3", "6", "1"],
  sequence: ["X", "Y", "Z"],
  graph: ["P", "Q", "R"],
  flow: ["First step", "Check?", "Next step", "Other step"],
  timeline: ["1969", "Moon landing"],
  function: ["x^2-1"],
  chart: ["Jan", "4", "Feb", "7"],
};

/** Words in a question that say which kind of picture is wanted */
const TOPICS: Record<Kind, RegExp> = {
  tree: /\b(?:trees?|bst|heaps?)\b/i,
  sort: /\b(?:\w*sort(?:s|ed|ing)?|bubble)\b/i,
  sequence: /\b(?:stacks?|queues?|linked lists?|push|pop|enqueue|dequeue)\b/i,
  graph: /\b(?:graphs?|breadth|depth|bfs|dfs|shortest|dijkstra\w*|edges?)\b/i,
  flow: /\bflowcharts?\b/i,
  timeline: /\btime ?lines?\b/i,
  function: /\b(?:plot|functions?|curves?|graphs?|parabola|equation)\b/i,
  chart: /\b(?:charts?|graphs?|plot|bars?)\b/i,
};
const WALK_RE = /\b(?:walk\w*|travers\w*|(?:in|pre|post|level)[- ]?order)\b/i;
const FORMULA_RE = /[=^²³]|\b(?:sin|cos|tan|log|ln|exp|sqrt)\b|\d\s*\*?\s*x\b|\bx\s*[-+*/]\s*\d/i;
/** Numbers that count or name something, and are no values: "4 numbers", "in 3 steps", "class 10", "in C" */
const NO_VALUES_RE = new RegExp(
  "\\b\\d+(?:st|nd|rd|th)?[\\s-]*(?:numbers?|values?|items?|elements?|nodes?|levels?|steps?|times|passes|rounds" +
    "|things|people|words|lines|sentences?|minutes?|seconds?|years?)\\b" +
    "|\\b(?:class|grade|level|age|am|i'm|chapter|lesson|exercise|question|problem|page|part|step|year|version)\\s+\\d+\\b" +
    "|\\b(?:in|using|with)\\s+[cdr]\\b(?:\\+\\+|#)?",
  "gi",
);

const bare = (formula: string) => formula.toLowerCase().replace(/\s/g, "").replace(/\*\*/g, "^").replace(/²/g, "^2");

function shown(picture: Picture): string[] {
  switch (picture.kind) {
    case "tree":
    case "sort":
      return picture.values.map(String);
    case "sequence":
      return [...picture.values, ...picture.actions.flatMap((a) => a.value ?? [])];
    case "graph":
      return picture.graph.nodes;
    case "flow":
      return picture.boxes;
    case "timeline":
      return picture.events.flatMap((e) => [e.when, e.what]);
    case "function":
      return [bare(picture.text)];
    case "chart":
      return picture.bars.flatMap((b) => [b.label, String(b.value)]);
  }
}

/** Only the words and numbers of a text, with a space around each */
const plain = (text: string) => ` ${(text.toLowerCase().match(/\p{L}+|\d+(?:\.\d+)?/gu) ?? []).join(" ")} `;

/** The values that a question names */
function given(question: string, kind: Kind): string[] {
  const text = question.replace(NO_VALUES_RE, " ").replace(/(^|[.!?]\s+)A\b/g, "$1");
  const found: string[] = [...(text.match(/\d+(?:\.\d+)?/g) ?? [])];
  if (kind === "sequence" || kind === "graph") {
    const lists = text.match(/\b[A-Z]\w*(?:,\s+[A-Z]\w*)+(?:,?\s+and\s+[A-Z]\w*)?/g) ?? [];
    found.push(...(text.match(/\b[A-HJ-Z]\b/g) ?? []), ...lists.flatMap((l) => l.split(/,?\s+and\s+|,\s+/)));
  }
  return found;
}

/** Tell whether a picture is an example of the skill, although the question asked for something else. */
export function isCopied(picture: Picture, question = ""): boolean {
  const { kind } = picture;
  const parts = shown(picture);
  const examples = EXAMPLES[kind].map((e) => e.toLowerCase());
  if (!question.trim() || !parts.length || !parts.every((p) => examples.includes(p.toLowerCase()))) return false;

  const asked = question.replace(/\bflow[- ]charts?\b/gi, "flowchart");
  if (kind === "function" ? bare(asked).includes(parts[0]) : parts.every((p) => plain(asked).includes(plain(p)))) {
    return false; // these are the values of the question
  }
  // Boxes such as "First step" and a timeline with one event say nothing about any question
  if (kind === "flow" || kind === "timeline") return !/\b(?:example|sample|looks? like)\b/i.test(asked);

  const topics = Object.keys(TOPICS).filter((k) => TOPICS[k as Kind].test(asked));
  if (topics.length && !topics.includes(kind)) return true;
  if (kind === "function") return FORMULA_RE.test(asked);

  const seen = [...parts];
  if (kind === "tree") {
    const { action } = picture;
    if (WALK_RE.test(asked) && !(action && "walk" in action)) return true;
    if (action && "insert" in action) seen.push(String(action.insert));
    if (action && "find" in action) seen.push(String(action.find));
  }
  const values = given(asked, kind);
  // One number is no list to sort or to put into a chart, but it can be the one to insert into a tree
  const fewest = kind === "sort" || kind === "chart" ? 2 : 1;
  return values.length >= fewest && values.some((v) => !seen.includes(v));
}

const BLOCK_RE = /^[ \t]*(`{3,}|~{3,})[ \t]*picture\b[^\n]*\n([\s\S]*?)\n[ \t]*\1/gim;

/** Tell whether an answer had only copied pictures, so that the reader sees none. */
export function leavesOutItsPicture(answer: string, question?: string): boolean {
  const pictures = [...answer.matchAll(BLOCK_RE)].map((block) => readPicture(block[2])).filter((p) => p !== null);
  return pictures.length > 0 && pictures.every((p) => isCopied(p, question));
}
