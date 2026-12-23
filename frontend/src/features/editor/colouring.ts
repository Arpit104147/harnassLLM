import { escapeHtml, splitLines } from "./highlightLines";
import { columnsOf } from "./textOps";

/** A file longer than this is shown without colours, so that typing stays fast. */
export const MAX_COLOURED_LINES = 5_000;
const MAX_COLOURED_CHARS = 400_000;
/** More changed lines than this wait for the whole file to be coloured */
const MAX_LINES_AT_ONCE = 40;

type Highlighter = typeof import("highlight.js/lib/common").default;

/** The layer of coloured lines below the text field. Only lines that changed are touched. */
export class Colouring {
  private lines: string[] = [];
  private shown: string[] = [];
  private widths: number[] = [];
  private language = "";
  private version = 0;
  private sent = 0;
  private worker: Worker | null = null;
  private highlighter: Highlighter | null = null;
  private timer = 0;
  private closed = false;

  constructor(private readonly layer: HTMLElement) {
    layer.textContent = "";
    void import("highlight.js/lib/common").then((mod) => {
      if (this.closed) return;
      this.highlighter = mod.default;
      this.later(0);
    });
    if (typeof Worker === "undefined") return;
    try {
      this.worker = new Worker(new URL("./highlight.worker.ts", import.meta.url), { type: "module" });
      this.worker.onmessage = (e: MessageEvent<{ id: number; lines: string[] }>) => {
        this.sent = 0;
        if (e.data.id === this.version) this.apply(e.data.lines);
        else this.later(0);
      };
      this.worker.onerror = () => {
        this.worker?.terminate();
        this.worker = null;
        this.later(0);
      };
    } catch {
      this.worker = null;
    }
  }

  close() {
    this.closed = true;
    window.clearTimeout(this.timer);
    this.worker?.terminate();
    this.worker = null;
  }

  private get coloured(): boolean {
    return this.language !== "" && this.lines.length <= MAX_COLOURED_LINES + 1;
  }

  private line(text: string): string {
    const hljs = this.highlighter;
    if (!hljs || !this.coloured || text.length > 2_000 || !hljs.getLanguage(this.language)) {
      return escapeHtml(text);
    }
    return hljs.highlight(text, { language: this.language, ignoreIllegals: true }).value;
  }

  /** Show the text. Lines that stayed keep their elements. */
  show(text: string, language: string) {
    const next = text.split("\n");
    const recolour = language !== this.language;
    this.language = language;
    this.version += 1;
    const old = recolour ? [] : this.lines;
    if (recolour) {
      this.layer.textContent = "";
      this.shown = [];
      this.widths = [];
    }
    let head = 0;
    while (head < old.length && head < next.length && old[head] === next[head]) head++;
    let tail = 0;
    while (
      tail < old.length - head &&
      tail < next.length - head &&
      old[old.length - 1 - tail] === next[next.length - 1 - tail]
    ) tail++;
    this.lines = next;
    const gone = old.length - head - tail;
    const added = next.slice(head, next.length - tail);
    const nodes = this.layer.children;
    const html = added.map((l) => (added.length > MAX_LINES_AT_ONCE ? escapeHtml(l) : this.line(l)));
    const same = Math.min(gone, html.length);
    for (let i = 0; i < same; i++) nodes[head + i].innerHTML = html[i];
    for (let i = same; i < gone; i++) nodes[head + same].remove();
    if (html.length > same) {
      const made = document.createDocumentFragment();
      for (const line of html.slice(same)) {
        const div = document.createElement("div");
        div.innerHTML = line;
        made.appendChild(div);
      }
      this.layer.insertBefore(made, nodes[head + same] ?? null);
    }
    this.shown.splice(head, gone, ...html);
    this.widths.splice(head, gone, ...added.map(columnsOf));
    this.later(recolour ? 0 : 120);
  }

  /** The number of places of the longest line, so that nothing has to measure the whole layer */
  get columns(): number {
    let most = 0;
    for (const width of this.widths) if (width > most) most = width;
    return most;
  }

  private later(wait: number) {
    window.clearTimeout(this.timer);
    this.timer = window.setTimeout(() => this.whole(), wait);
  }

  /** Colour all of it, which gets right what one line alone cannot know */
  private whole() {
    if (this.closed || !this.coloured) return;
    const code = this.lines.join("\n");
    if (code.length > MAX_COLOURED_CHARS) return;
    if (this.worker) {
      // One at a time: the answer to an old text asks again
      if (this.sent) return;
      this.sent = this.version;
      this.worker.postMessage({ id: this.version, code, language: this.language });
      const asked = this.version;
      window.setTimeout(() => {
        if (this.closed || this.sent !== asked) return;
        // Neither an answer nor an error: do it here from now on
        this.worker?.terminate();
        this.worker = null;
        this.sent = 0;
        this.later(0);
      }, 5_000);
    } else if (this.highlighter?.getLanguage(this.language)) {
      const html = this.highlighter.highlight(code, { language: this.language, ignoreIllegals: true }).value;
      this.apply(splitLines(html));
    }
  }

  private apply(html: string[]) {
    const nodes = this.layer.children;
    for (let i = 0; i < nodes.length && i < html.length; i++) {
      if (this.shown[i] !== html[i]) {
        nodes[i].innerHTML = html[i];
        this.shown[i] = html[i];
      }
    }
  }
}
