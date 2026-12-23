import { describe, expect, it } from "vitest";
import { splitLines } from "../features/editor/highlightLines";
import { languageOf } from "../features/editor/languages";
import * as ops from "../features/editor/textOps";

const apply = (value: string, change: ops.Change | null) =>
  change ? value.slice(0, change.from) + change.text + value.slice(change.to) : value;

describe("the keys of the editor", () => {
  it("indents and outdents the selected lines, and only those", () => {
    const text = "a\n\nb\nc";
    const change = ops.tab(text, 0, 5, "  ")!; // up to the start of line "c"
    expect(apply(text, change)).toBe("  a\n\n  b\nc");
    expect(apply(apply(text, change), ops.untab(apply(text, change), 0, 9, "  "))).toBe(text);
    expect(apply("ab", ops.tab("ab", 1, 1, "    "))).toBe("a   b");
    expect(ops.untab("a", 0, 0, "  ")).toBeNull();
  });

  it("takes the indentation that the file uses", () => {
    expect(ops.indentUnit("x:\n\ty", "python")).toBe("\t");
    expect(ops.indentUnit("a {\n  b\n    c", "css")).toBe("  ");
    expect(ops.indentUnit("", "python")).toBe("    ");
    expect(ops.indentUnit("", "javascript")).toBe("  ");
  });

  it("keeps the indentation on a new line, one step more after an opening bracket", () => {
    expect(apply("  a", ops.newline("  a", 3, 3, "  ", "javascript"))).toBe("  a\n  ");
    expect(apply("if x:", ops.newline("if x:", 5, 5, "    ", "python"))).toBe("if x:\n    ");
    const pair = ops.newline("f({})", 3, 3, "  ", "javascript");
    expect(apply("f({})", pair)).toBe("f({\n  \n})");
    expect(pair.select).toEqual([6, 6]);
  });

  it("comments lines out and back in, also where a comment needs an end", () => {
    const code = "  a = 1\n\n  b = 2";
    const out = apply(code, ops.toggleComment(code, 0, code.length, ["#"]));
    expect(out).toBe("  # a = 1\n\n  # b = 2");
    expect(apply(out, ops.toggleComment(out, 0, out.length, ["#"]))).toBe(code);
    const css = apply("a {}", ops.toggleComment("a {}", 0, 0, ["/*", "*/"]));
    expect(css).toBe("/* a {} */");
    expect(apply(css, ops.toggleComment(css, 0, 0, ["/*", "*/"]))).toBe("a {}");
  });

  it("finds the partner of a bracket", () => {
    expect(ops.matchBrackets("f(a(b))", 2)).toEqual([1, 6]);
    expect(ops.matchBrackets("f(a(b))", 7)).toEqual([6, 1]);
    expect(ops.matchBrackets("(", 1)).toBeNull();
  });

  it("knows lines, and the smallest part that changed", () => {
    expect(ops.lineAndColumn("ab\ncd", 4)).toEqual([2, 2]);
    expect(ops.offsetOfLine("ab\ncd\ne", 3)).toBe(6);
    expect(ops.offsetOfLine("ab", 9)).toBe(0);
    expect(ops.smallestChange("one two one", "one 2 one")).toEqual({ from: 4, to: 7, text: "2" });
  });
});

describe("the colours", () => {
  it("cuts coloured text into lines that each stand alone", () => {
    expect(splitLines('<span class="c">a\nb</span> c')).toEqual([
      '<span class="c">a</span>',
      '<span class="c">b</span> c',
    ]);
  });

  it("knows the language by the name of the file", () => {
    expect(languageOf("src/app.PY").name).toBe("Python");
    expect(languageOf("Makefile").id).toBe("makefile");
    expect(languageOf(".env").id).toBe("");
  });
});
