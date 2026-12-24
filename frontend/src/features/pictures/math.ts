/**
 * Find the formulas in a Markdown text. Models write `$..$`, `$$..$$`, `\(..\)` and `\[..\]`;
 * the reader of Markdown only knows the dollars, and it would also take money for a formula.
 */

// What is never looked into: code, addresses and escaped signs
const SKIP = String.raw`(?<fence>^[ \t]*(?<mark>\x60{3,}|~{3,})[\s\S]*?(?:^[ \t]*\k<mark>[\x60~]*[ \t]*$|(?![\s\S])))|(?<code>(?<ticks>\x60+)(?:(?!\k<ticks>)[\s\S])+\k<ticks>)|(?<url>https?://[^\s)]+)`;
const MATH = String.raw`\\\[(?<square>[\s\S]+?)\\\]|\\\((?<round>[\s\S]+?)\\\)|(?<escaped>\\[\s\S])|\$\$(?<double>(?:\\[\s\S]|[^$\\])+?)\$\$|(?<![\\\w$])\$(?<single>(?![\s$])(?:\\.|[^$\\\n]|\n(?![ \t]*\n))+?(?<![\s\\]))\$(?![\d$])|(?<dollar>\$)`;
const FIND = new RegExp(`${SKIP}|${MATH}`, "gm");

const asWritten = (text: string) => text.replace(/[!-/:-@[-`{-~]/g, "\\$&");

export interface Prepared {
  text: string;
  /** Whether there is a formula at all */
  math: boolean;
}

/** `fits` says whether a formula can be drawn; one that cannot is shown as it was written. */
export function prepareMath(source: string, fits: (tex: string) => boolean = () => true): Prepared {
  // A block that starts indented is code
  if (!/\$|\\[([]/.test(source) || /^(?: {4}|\t)/.test(source)) return { text: source, math: false };
  let math = false;
  const text = source.replace(FIND, (all: string, ...rest) => {
    const found = rest[rest.length - 1] as Record<string, string | undefined>;
    const offset = rest[rest.length - 3] as number;
    if (found.dollar) return "\\$";
    const display = found.square ?? found.double;
    const tex = display ?? found.round ?? found.single;
    if (tex === undefined) return all;
    if (!fits(tex.trim())) return asWritten(all);
    math = true;
    if (display === undefined) return `$${tex.trim()}$`;
    // Alone on its lines it gets a row of its own, also inside a list
    const before = source.slice(source.lastIndexOf("\n", offset - 1) + 1, offset);
    const alone = /^[ \t]*$/.test(before) && /^[ \t]*[.,]?[ \t]*(\n|$)/.test(source.slice(offset + all.length));
    if (!alone) return `$$${tex.trim()}$$`;
    const body = tex.trim().split("\n").map((line) => before + line.trim()).join("\n");
    return `$$\n${body}\n${before}$$`;
  });
  // Without a formula the text stays as it is, dollars and all
  return math ? { text, math } : { text: source, math };
}
