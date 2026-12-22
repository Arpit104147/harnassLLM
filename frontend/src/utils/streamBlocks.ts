export interface MarkdownBlock {
  id: string;
  kind: "code" | "heading" | "list" | "paragraph";
  content: string;
  lang?: string;
  level?: number;
}

// Fence opener, optionally right after a list marker ("- ```bash"). The label may be
// anything except backticks: "c#", "python title=x" and "src/app.py" are all common.
const FENCE_OPEN_RE = /^(\s*(?:(?:[-*+]|\d+\.)\s+)?)(`{3,}|~{3,})([^`]*)$/;
const FENCE_CLOSE_RE = /^(\s*)(`{3,}|~{3,})\s*$/;
const HEADING_RE = /^(#{1,3})(?:\s+(.*))?$/;
const LIST_ITEM_RE = /^\s*(?:[-*+]|\d+\.)\s+/;

function closesFence(line: string, marker: string, indent: number): boolean {
  const m = line.match(FENCE_CLOSE_RE);
  return (
    m !== null &&
    m[1].length <= indent + 3 &&
    m[2][0] === marker[0] &&
    m[2].length >= marker.length
  );
}

function startsNewBlock(line: string): boolean {
  return FENCE_OPEN_RE.test(line) || HEADING_RE.test(line) || LIST_ITEM_RE.test(line);
}

/**
 * Split Markdown deterministically into stable blocks so completed prefix blocks
 * can stay memoized via React.memo during 5-6 tok/s streaming without flicker.
 *
 * Every branch must consume at least one line: this runs on each render, so a line
 * that no branch consumes would freeze the whole app.
 */
export function parseMarkdownBlocks(raw: string): MarkdownBlock[] {
  if (!raw) return [];
  const lines = raw.split(/\r?\n/);
  const blocks: MarkdownBlock[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    i += 1;

    if (!line.trim()) continue;

    // Fenced code block (even if unclosed mid-stream)
    const fence = line.match(FENCE_OPEN_RE);
    if (fence) {
      const indent = fence[1].length;
      const indentRe = new RegExp(`^\\s{0,${indent}}`);
      const codeLines: string[] = [];
      while (i < lines.length && !closesFence(lines[i], fence[2], indent)) {
        codeLines.push(lines[i].replace(indentRe, ""));
        i += 1;
      }
      i += 1; // closing fence
      blocks.push({
        id: `b_${blocks.length}`,
        kind: "code",
        lang: fence[3].trim().split(/\s+/)[0],
        content: codeLines.join("\n"),
      });
      continue;
    }

    const heading = line.match(HEADING_RE);
    if (heading) {
      // "## " with no text yet is a heading still being streamed
      if (heading[2]) {
        blocks.push({
          id: `b_${blocks.length}`,
          kind: "heading",
          level: heading[1].length,
          content: heading[2],
        });
      }
      continue;
    }

    // Bullet or numbered list block
    if (LIST_ITEM_RE.test(line)) {
      const listLines = [line.replace(LIST_ITEM_RE, "")];
      while (
        i < lines.length &&
        LIST_ITEM_RE.test(lines[i]) &&
        !FENCE_OPEN_RE.test(lines[i])
      ) {
        listLines.push(lines[i].replace(LIST_ITEM_RE, ""));
        i += 1;
      }
      blocks.push({
        id: `b_${blocks.length}`,
        kind: "list",
        content: listLines.join("\n"),
      });
      continue;
    }

    // Paragraph until blank line, heading, list, or code fence
    const paraLines = [line];
    while (i < lines.length && lines[i].trim() && !startsNewBlock(lines[i])) {
      paraLines.push(lines[i]);
      i += 1;
    }
    blocks.push({
      id: `b_${blocks.length}`,
      kind: "paragraph",
      content: paraLines.join("\n"),
    });
  }

  return blocks;
}

export interface DiffLine {
  kind: "add" | "del" | "hunk" | "meta" | "ctx";
  text: string;
}

export function classifyDiffLines(diffText: string): DiffLine[] {
  if (!diffText) return [];
  return diffText.split(/\r?\n/).map((line) => {
    if (line.startsWith("+++") || line.startsWith("---")) {
      return { kind: "meta", text: line };
    }
    if (line.startsWith("@@")) {
      return { kind: "hunk", text: line };
    }
    if (line.startsWith("+")) {
      return { kind: "add", text: line };
    }
    if (line.startsWith("-")) {
      return { kind: "del", text: line };
    }
    return { kind: "ctx", text: line };
  });
}

export function isNearScrollBottom(
  metrics: { scrollHeight: number; scrollTop: number; clientHeight: number },
  thresholdPx = 36,
): boolean {
  const distanceFromBottom =
    metrics.scrollHeight - (metrics.scrollTop + metrics.clientHeight);
  return distanceFromBottom <= thresholdPx;
}
