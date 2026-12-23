/** The changes that keys of the editor make, as "replace this part by that text". */

export interface Change {
  from: number;
  to: number;
  text: string;
  /** What is selected afterwards */
  select: [number, number];
}

const lineStart = (value: string, at: number) => value.lastIndexOf("\n", at - 1) + 1;
const lineEnd = (value: string, at: number) => {
  const end = value.indexOf("\n", at);
  return end < 0 ? value.length : end;
};

/** What one press of Tab puts in: a tab if the file uses tabs, else its number of spaces. */
export function indentUnit(value: string, language: string): string {
  if (/^\t/m.test(value)) return "\t";
  let smallest = 0;
  for (const m of value.slice(0, 20_000).matchAll(/^( +)\S/gm)) {
    const n = m[1].length;
    if (n > 1 && (!smallest || n < smallest)) smallest = n;
  }
  const usual = ["python", "rust", "go", "java", "c", "cpp", ""].includes(language) ? 4 : 2;
  return " ".repeat(smallest ? Math.min(smallest, 8) : usual);
}

/** The whole lines that the selection touches */
function block(value: string, start: number, end: number) {
  const from = lineStart(value, start);
  // A selection that ends right after a line break does not include the next line
  const to = lineEnd(value, end > start && value[end - 1] === "\n" ? end - 1 : end);
  return { from, to, lines: value.slice(from, to).split("\n") };
}

/** Put a new block in place of the old one, keeping the selection on the same text. */
function replaceBlock(
  value: string, start: number, end: number, change: (line: string, i: number) => string,
): Change | null {
  const { from, to, lines } = block(value, start, end);
  const changed = lines.map(change);
  const text = changed.join("\n");
  if (text === value.slice(from, to)) return null;
  const first = changed[0].length - lines[0].length;
  const newStart = Math.max(from, start + first);
  const newEnd = start === end ? newStart : Math.max(newStart, end + text.length - (to - from));
  return { from, to, text, select: [newStart, newEnd] };
}

export function tab(value: string, start: number, end: number, unit: string): Change | null {
  if (value.slice(start, end).includes("\n")) {
    return replaceBlock(value, start, end, (line) => (line ? unit + line : line));
  }
  const column = start - lineStart(value, start);
  const text = unit === "\t" ? "\t" : " ".repeat(unit.length - (column % unit.length));
  return { from: start, to: end, text, select: [start + text.length, start + text.length] };
}

export function untab(value: string, start: number, end: number, unit: string): Change | null {
  const width = unit === "\t" ? 4 : unit.length;
  return replaceBlock(value, start, end, (line) =>
    line.startsWith("\t") ? line.slice(1) : line.slice(Math.min(width, line.length - line.trimStart().length)),
  );
}

/** A new line with the indentation of this one, one step more after an opening bracket. */
export function newline(value: string, start: number, end: number, unit: string, language: string): Change {
  const before = value.slice(lineStart(value, start), start);
  const indent = /^[ \t]*/.exec(before)![0];
  const opens = language === "python" ? /[([{:]\s*$/ : /[([{]\s*$/;
  const more = opens.test(before) ? unit : "";
  let text = "\n" + indent + more;
  const caret = start + text.length;
  // Between the two brackets of a pair, the closing one gets a line of its own
  const pair = before.trimEnd().slice(-1) + value[end];
  if (more && ["()", "[]", "{}"].includes(pair)) text += "\n" + indent;
  return { from: start, to: end, text, select: [caret, caret] };
}

/** Comment the lines out, or back in if all of them are commented. */
export function toggleComment(
  value: string, start: number, end: number, comment: [string, string?],
): Change | null {
  const [open, close] = comment;
  const { lines } = block(value, start, end);
  const used = lines.filter((l) => l.trim());
  if (used.length === 0) return null;
  const commented = used.every((l) => l.trim().startsWith(open) && (!close || l.trimEnd().endsWith(close)));
  const column = Math.min(...used.map((l) => l.length - l.trimStart().length));
  return replaceBlock(value, start, end, (line) => {
    if (!line.trim()) return line;
    if (!commented) {
      return `${line.slice(0, column)}${open} ${line.slice(column)}${close ? ` ${close}` : ""}`;
    }
    const at = line.indexOf(open);
    let rest = line.slice(at + open.length);
    if (rest.startsWith(" ")) rest = rest.slice(1);
    if (close) rest = rest.trimEnd().slice(0, -close.length).replace(/ $/, "");
    return line.slice(0, at) + rest;
  });
}

const PAIRS: Record<string, [string, 1 | -1]> = {
  "(": [")", 1], "[": ["]", 1], "{": ["}", 1], ")": ["(", -1], "]": ["[", -1], "}": ["{", -1],
};

/** The places of the bracket beside the caret and of its partner. */
export function matchBrackets(value: string, caret: number): [number, number] | null {
  for (const at of [caret - 1, caret]) {
    const own = value[at];
    const pair = own === undefined ? undefined : PAIRS[own];
    if (!pair) continue;
    const [other, step] = pair;
    let depth = 0;
    for (let i = at, seen = 0; i >= 0 && i < value.length && seen < 100_000; i += step, seen++) {
      if (value[i] === own) depth++;
      else if (value[i] === other && --depth === 0) return [at, i];
    }
  }
  return null;
}

/** How many places of the fixed font a line takes, counted generously for wide signs. */
export function columnsOf(line: string): number {
  if (/^[ -~]*$/.test(line)) return line.length;
  let columns = 0;
  for (let i = 0; i < line.length; i++) {
    const code = line.charCodeAt(i);
    columns += code === 9 ? 4 - (columns % 4) : code > 0x2ff ? 2 : 1;
  }
  return columns;
}

export function lineAndColumn(value: string, at: number): [number, number] {
  let line = 1;
  for (let i = value.indexOf("\n"); i >= 0 && i < at; i = value.indexOf("\n", i + 1)) line++;
  return [line, at - lineStart(value, at) + 1];
}

/** Where a line starts, counted from 1 */
export function offsetOfLine(value: string, line: number): number {
  let at = 0;
  for (let n = 1; n < line; n++) {
    const next = value.indexOf("\n", at);
    if (next < 0) break;
    at = next + 1;
  }
  return at;
}

/** The smallest part that has to be replaced to turn one text into the other. */
export function smallestChange(before: string, after: string): { from: number; to: number; text: string } {
  let from = 0;
  while (from < before.length && from < after.length && before[from] === after[from]) from++;
  let tail = 0;
  while (
    tail < before.length - from && tail < after.length - from &&
    before[before.length - 1 - tail] === after[after.length - 1 - tail]
  ) tail++;
  return { from, to: before.length - tail, text: after.slice(from, after.length - tail) };
}
