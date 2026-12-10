export interface MarkdownBlock {
  id: string;
  kind: "code" | "heading" | "list" | "paragraph";
  content: string;
  lang?: string;
  level?: number;
}

/**
 * Split Markdown deterministically into stable blocks so completed prefix blocks
 * can stay memoized via React.memo during 5-6 tok/s streaming without flicker.
 */
export function parseMarkdownBlocks(raw: string): MarkdownBlock[] {
  if (!raw) return [];
  const lines = raw.split(/\r?\n/);
  const blocks: MarkdownBlock[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    // Fenced code block (even if unclosed mid-stream)
    const fenceMatch = line.match(/^```([\w.+-]*)\s*$/);
    if (fenceMatch) {
      const lang = fenceMatch[1] || "";
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length && !/^```\s*$/.test(lines[i])) {
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length && /^```\s*$/.test(lines[i])) {
        i += 1;
      }
      blocks.push({
        id: `b_${blocks.length}`,
        kind: "code",
        lang,
        content: codeLines.join("\n"),
      });
      continue;
    }

    // Blank line skip
    if (!line.trim()) {
      i += 1;
      continue;
    }

    // Heading
    const headMatch = line.match(/^(#{1,3})\s+(.+)$/);
    if (headMatch) {
      blocks.push({
        id: `b_${blocks.length}`,
        kind: "heading",
        level: headMatch[1].length,
        content: headMatch[2],
      });
      i += 1;
      continue;
    }

    // Bullet or numbered list block
    if (/^\s*(?:[-*+]|\d+\.)\s+/.test(line)) {
      const listLines: string[] = [];
      while (i < lines.length && /^\s*(?:[-*+]|\d+\.)\s+/.test(lines[i])) {
        listLines.push(lines[i].replace(/^\s*(?:[-*+]|\d+\.)\s+/, ""));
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
    const paraLines: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^```/.test(lines[i]) &&
      !/^#{1,3}\s+/.test(lines[i]) &&
      !/^\s*(?:[-*+]|\d+\.)\s+/.test(lines[i])
    ) {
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
