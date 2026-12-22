const FENCE_RE = /^\s*(?:(?:[-*+]|\d+[.)])\s+)?(`{3,}|~{3,})([^`]*)$/;
const LIST_ITEM_RE = /^\s*(?:[-*+]|\d+[.)])\s+/;

/**
 * Split Markdown into blocks at blank lines, so only the last one has to be drawn again
 * while an answer is being written. Code blocks and lists stay in one piece.
 */
export function splitMarkdown(text: string): string[] {
  const blocks: string[] = [];
  let current: string[] = [];
  let fence = "";
  let blank = false;

  const close = () => {
    if (current.some((line) => line.trim())) blocks.push(current.join("\n"));
    current = [];
  };

  for (const line of text.split(/\r?\n/)) {
    const mark = line.match(FENCE_RE);
    if (fence) {
      current.push(line);
      if (mark && !mark[2].trim() && mark[1].startsWith(fence)) fence = "";
      continue;
    }
    if (!line.trim()) {
      blank = true;
      current.push(line);
      continue;
    }
    const inList = LIST_ITEM_RE.test(current.find((l) => l.trim()) ?? "");
    const continues = inList && (/^\s{2,}/.test(line) || LIST_ITEM_RE.test(line));
    if (blank && !continues) close();
    blank = false;
    current.push(line);
    if (mark) fence = mark[1];
  }
  close();
  return blocks;
}
