import { escapeHtml, splitLines } from "./highlightLines";
import { columnsOf } from "./textOps";

/** A file longer than this is shown without colours, so that typing stays fast. */
export const MAX_COLOURED_LINES = 5_000;
const MAX_COLOURED_CHARS = 400_000;
/** More changed lines than this wait for the whole file to be coloured */
const MAX_LINES_AT_ONCE = 40;

type Highlighter = typeof import("highlight.js/lib/common").default;
type WorkerReply = { requestId: number; id: number; lines: string[] };

/** Single ref-counted worker shared by all open editor tabs. */
class SharedHighlightWorker {
  private worker: Worker | null = null;
  private refs = 0;
  private nextRequest = 1;
  private pending = new Map<number, { onResult: (id: number, lines: string[]) => void; onError: () => void; timer: number }>();

  acquire(): boolean {
    if (typeof Worker === "undefined") return false;
    if (!this.worker) {
      try {
        this.worker = new Worker(new URL("./highlight.worker.ts", import.meta.url), { type: "module" });
        this.worker.onmessage = (e: MessageEvent<WorkerReply>) => {
          const entry = this.pending.get(e.data.requestId);
          if (!entry) return;
          this.pending.delete(e.data.requestId);
          window.clearTimeout(entry.timer);
          entry.onResult(e.data.id, e.data.lines);
        };
        this.worker.onerror = () => this.resetAll();
      } catch {
        this.worker = null;
        return false;
      }
    }
    this.refs += 1;
    return true;
  }

  release() {
    this.refs = Math.max(0, this.refs - 1);
    if (this.refs === 0 && this.worker) {
      this.worker.terminate();
      this.worker = null;
      for (const entry of this.pending.values()) window.clearTimeout(entry.timer);
      this.pending.clear();
    }
  }

  send(id: number, code: string, language: string, onResult: (id: number, lines: string[]) => void, onError: () => void): number | null {
    if (!this.worker) return null;
    const requestId = this.nextRequest++;
    const timer = window.setTimeout(() => {
      if (!this.pending.has(requestId)) return;
      this.resetAll();
    }, 5_000);
    this.pending.set(requestId, { onResult, onError, timer });
    this.worker.postMessage({ requestId, id, code, language });
    return requestId;
  }

  cancel(requestId: number) {
    const entry = this.pending.get(requestId);
    if (!entry) return;
    window.clearTimeout(entry.timer);
    this.pending.delete(requestId);
  }

  private resetAll() {
    const failed = [...this.pending.values()];
    this.pending.clear();
    for (const entry of failed) window.clearTimeout(entry.timer);
    this.worker?.terminate();
    this.worker = null;
    for (const entry of failed) entry.onError();
  }
}

const sharedWorker = new SharedHighlightWorker();

/** The layer of coloured lines below the text field. Only lines that changed are touched. */
export class Colouring {
  private lines: string[] = [];
  private shown: string[] = [];
  private widths: number[] = [];
  private language = "";
  private version = 0;
  private sentRequest: number | null = null;
  private usesWorker = false;
  private highlighter: Highlighter | null = null;
  private timer = 0;
  private closed = false;

  constructor(private readonly layer: HTMLElement) {
    layer.textContent = "";
    void import("highlight.js/lib/common")
      .then((mod) => {
        if (this.closed) return;
        this.highlighter = mod.default;
        this.later(0);
      })
      .catch(() => {});
    this.usesWorker = sharedWorker.acquire();
  }

  close() {
    this.closed = true;
    window.clearTimeout(this.timer);
    if (this.sentRequest !== null) {
      sharedWorker.cancel(this.sentRequest);
      this.sentRequest = null;
    }
    if (this.usesWorker) {
      sharedWorker.release();
      this.usesWorker = false;
    }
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
    if (this.usesWorker) {
      if (this.sentRequest !== null) return;
      const requestId = sharedWorker.send(
        this.version,
        code,
        this.language,
        (id, lines) => {
          this.sentRequest = null;
          if (this.closed) return;
          if (id === this.version) this.apply(lines);
          else this.later(0);
        },
        () => {
          this.sentRequest = null;
          if (this.usesWorker) {
            sharedWorker.release();
            this.usesWorker = false;
          }
          if (!this.closed) this.later(0);
        },
      );
      if (requestId !== null) {
        this.sentRequest = requestId;
        return;
      }
      sharedWorker.release();
      this.usesWorker = false;
    }
    if (this.highlighter?.getLanguage(this.language)) {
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
