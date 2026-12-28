/** What the research screen says and marks, worked out from the research alone. */
import type { TimelineEntry } from "../../state/timeline";
import type { ResearchPart as Part, Research } from "../../api/client";

export type Aim = Research["aim"];

const count = (n: number, one: string) => `${n} ${one}${n === 1 ? "" : "s"}`;

/** The small label under a part. */
export function partLabel(part: Part): string {
  if (part.kind === "way") {
    const labels: Partial<Record<Part["status"], string>> = {
      open: "Waiting",
      done: "Worked out",
      not_found: "Could not be worked out",
    };
    return labels[part.status] ?? "Working it out";
  }
  const why = part.why ? `, ${part.why.charAt(0).toLowerCase()}${part.why.slice(1)}` : "";
  const toTheWeb = part.why ? `${part.why}, so it searches the web` : "Searching the web";
  switch (part.status) {
    case "open":
      return "Waiting";
    case "deciding":
      return "Checking what the model knows";
    case "searching":
      return part.way === "knows" ? "Checking it with one search" : toTheWeb;
    case "reading":
      if (part.way === "files") return "Reading your files";
      return part.pages ? `Reading, ${count(part.pages, "page")} so far` : "Reading pages from the web";
    case "writing":
      return "Writing";
    case "not_found":
      return part.pages ? `Not found in ${count(part.pages, "page")}` : "Not found";
    case "done":
      if (part.way === "files") return `Your files: ${count(part.facts.length, "fact")} kept`;
      if (part.way !== "web") return `Model knows it${why}`;
      if (part.pages === 0) return "Model knows it, and a search says the same";
      return [
        `Web: ${count(part.pages, "page")} read`,
        `${count(part.facts.length, "fact")} kept`,
        part.dropped > 0 && `${part.dropped} dropped`,
      ]
        .filter(Boolean)
        .join(", ");
  }
}

export const isSettled = (part: Part) => part.status === "done" || part.status === "not_found";
export const isWorking = (research: Research) => research.status === "planning" || research.status === "running";

/** "2 of 4 parts done", the line that is read out. It changes only when a part is finished. */
export function progressLine(research: Research): string {
  const { parts, status } = research;
  if (status === "done") return "The research is done.";
  if (parts.length === 0) {
    if (status !== "planning") return "";
    return research.aim === "solve" ? "Reading the problem." : "Splitting your question into parts.";
  }
  return `${parts.filter(isSettled).length} of ${count(parts.length, "part")} done.`;
}

/** Turn `[2]` into a link to source 2, so that it can be opened. Code is left as it is. */
export function linkSources(text: string, known: Set<number>): string {
  return text
    .split(/(```[\s\S]*?(?:```|$)|`[^`\n]*`)/)
    .map((piece, idx) =>
      idx % 2
        ? piece
        : piece.replace(/\[(\d+)\](?![(:])/g, (all, n) => (known.has(Number(n)) ? `[${n}](#source-${n})` : all)),
    )
    .join("");
}

/** 2026-07-15 as 15 Jul 2026 */
export const spokenDay = (day: string) =>
  new Date(`${day}T12:00`).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });

export const citesASource = (text: string) => /\[\d+\]/.test(text);

/** Cut a passage into pieces, with the quoted ones marked. Line breaks and spaces may differ. */
export function markQuotes(passage: string, quotes: string[]): { text: string; marked: boolean }[] {
  const found: [number, number][] = [];
  for (const quote of quotes) {
    const words = quote.trim().split(/\s+/).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
    if (!words[0]) continue;
    const at = new RegExp(words.join("\\s+"), "i").exec(passage);
    if (at) found.push([at.index, at.index + at[0].length]);
  }
  found.sort((a, b) => a[0] - b[0]);
  const pieces: { text: string; marked: boolean }[] = [];
  let done = 0;
  for (const [start, end] of found) {
    if (end <= done) continue;
    const from = Math.max(start, done);
    if (from > done) pieces.push({ text: passage.slice(done, from), marked: false });
    pieces.push({ text: passage.slice(from, end), marked: true });
    done = end;
  }
  if (done < passage.length) pieces.push({ text: passage.slice(done), marked: false });
  return pieces;
}

/** The question and the report are on screen as the research itself, so only the rest is the chat. */
export function followUps(timeline: TimelineEntry[], question: string): TimelineEntry[] {
  const asked = timeline.findIndex((e) => e.kind === "user" && e.text.trim() === question.trim());
  return timeline.filter((e, idx) => idx !== asked && !(e.kind === "assistant" && e.report));
}
