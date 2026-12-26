import type { DocumentSource } from "../../api/client";

/** "12 pages, about 9,000 tokens", as far as both are known */
export function fileSize(pages: number, tokens: number): string {
  if (!tokens) return "";
  const rounded = Number(tokens.toPrecision(2)).toLocaleString("en-US");
  const size = `about ${rounded} tokens`;
  return pages ? `${pages.toLocaleString("en-US")} page${pages === 1 ? "" : "s"}, ${size}` : size;
}

const list = (parts: string[]) =>
  parts.length < 2 ? parts.join("") : `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`;

export function placeName(unit: DocumentSource["unit"], place: string): string {
  if (!place) return "the beginning";
  if (unit === "page") return `page ${place}`;
  if (unit === "lines") return `lines ${place}`;
  if (unit === "sheet") return `sheet ${place}`;
  return `“${place}”`;
}

/** "From report.pdf, pages 3 and 7" */
export function sourceLine(source: DocumentSource): string {
  const places = [...new Set(source.passages.map((p) => p.place))];
  const plural = source.unit !== "section" && places.length > 1;
  const word = source.unit === "page" ? "page" : source.unit === "lines" ? "lines" : "";
  const where = word
    ? `${plural && word === "page" ? "pages" : word} ${list(places)}`
    : list(places.map((p) => placeName(source.unit, p)));
  const how =
    source.how === "spread"
      ? " (parts from all over it, because it is too long to read whole)"
      : source.how === "beginning"
        ? " (its beginning)"
        : "";
  return `From ${source.file}, ${where}${how}`;
}
