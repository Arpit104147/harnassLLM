const FENCE_RE = /^\s*(?:(?:[-*+]|\d+[.)])\s+)?(`{3,}|~{3,})([^`]*)$/;
const LIST_ITEM_RE = /^\s*(?:[-*+]|\d+[.)])\s+/;
const REF_DEF_RE = /^\s{0,3}\[([^\]]+)\]:\s+\S/;
const FOOTNOTE_DEF_RE = /^\s{0,3}\[\^([^\]]+)\]:\s*/;
const REF_USE_RE = /\]\[([^\]]+)\]|\[\s*([^\]]+?)\s*\](?!\s*[:(])/g;
const FOOTNOTE_USE_RE = /\[\^([^\]]+)\](?!:)/g;

function extractDefinitions(text: string): {
  refs: Map<string, string>;
  footnotes: Map<string, string>;
} {
  const refs = new Map<string, string>();
  const footnotes = new Map<string, string>();
  const lines = text.split(/\r?\n/);
  let fence = "";
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const mark = line.match(FENCE_RE);
    if (fence) {
      if (mark && !mark[2].trim() && mark[1].startsWith(fence)) fence = "";
      continue;
    }
    if (mark) {
      fence = mark[1];
      continue;
    }
    const fn = line.match(FOOTNOTE_DEF_RE);
    if (fn) {
      const id = fn[1];
      const defLines = [line];
      while (i + 1 < lines.length && (/^(?:\s{2,}|\t)/.test(lines[i + 1]) || !lines[i + 1].trim())) {
        if (!lines[i + 1].trim()) {
          if (i + 2 < lines.length && /^(?:\s{2,}|\t)/.test(lines[i + 2])) {
            defLines.push(lines[++i]);
            continue;
          }
          break;
        }
        defLines.push(lines[++i]);
      }
      footnotes.set(id, defLines.join("\n"));
      continue;
    }
    const ref = line.match(REF_DEF_RE);
    if (ref) {
      const id = ref[1].trim().toLowerCase();
      refs.set(id, line);
    }
  }
  return { refs, footnotes };
}

/**
 * Split Markdown into blocks at blank lines, so only the last one has to be drawn again
 * while an answer is being written. Code blocks and lists stay in one piece.
 * Top-level reference link and footnote definitions are attached to blocks that use them.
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

  if (blocks.length <= 1) return blocks;
  const { refs, footnotes } = extractDefinitions(text);
  if (refs.size === 0 && footnotes.size === 0) return blocks;

  return blocks.map((block) => {
    const extra: string[] = [];
    if (refs.size > 0) {
      for (const m of block.matchAll(REF_USE_RE)) {
        const key = (m[1] ?? m[2] ?? "").trim().toLowerCase();
        const def = refs.get(key);
        if (def && !block.includes(def) && !extra.includes(def)) extra.push(def);
      }
    }
    if (footnotes.size > 0) {
      for (const m of block.matchAll(FOOTNOTE_USE_RE)) {
        const def = footnotes.get(m[1]);
        if (def && !block.includes(def) && !extra.includes(def)) extra.push(def);
      }
    }
    return extra.length > 0 ? `${block}\n\n${extra.join("\n")}` : block;
  });
}
