// Colours a whole file beside the page, so that typing never waits for it
import hljs from "highlight.js/lib/common";
import { splitLines } from "./highlightLines";

self.onmessage = (e: MessageEvent<{ id: number; code: string; language: string }>) => {
  const { id, code, language } = e.data;
  const html = hljs.highlight(code, { language, ignoreIllegals: true }).value;
  self.postMessage({ id, lines: splitLines(html) });
};
