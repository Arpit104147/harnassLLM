import { describe, expect, it } from "vitest";
import CSS from "../styles/theme.css?raw";

function colours(selector: string): Record<string, string> {
  const start = CSS.indexOf(selector);
  const block = CSS.slice(start, CSS.indexOf("}", start));
  return Object.fromEntries([...block.matchAll(/--([\w-]+):\s*(#[0-9a-f]{6})/g)].map((m) => [m[1], m[2]]));
}

function brightness(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const part = parseInt(hex.slice(i, i + 2), 16) / 255;
    return part <= 0.03928 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [dark, light] = [brightness(a), brightness(b)].sort((x, y) => x - y);
  return (light + 0.05) / (dark + 0.05);
}

/** 4.5 to 1 is what the accessibility guidelines ask for (WCAG 2.2, level AA). */
describe.each(["light", "dark"] as const)("text in the %s theme", (theme) => {
  const t = colours(`[data-theme="${theme}"]`);
  const surfaces = ["bg-canvas", "bg-surface", "bg-elevated", "bg-hover"];

  it.each(["text-primary", "text-secondary", "text-muted", "accent-text", "ok", "warn", "err"])(
    "%s can be read on every background",
    (name) => {
      for (const surface of surfaces) {
        expect(contrast(t[name], t[surface]), `${name} on ${surface}`).toBeGreaterThanOrEqual(4.5);
      }
    },
  );

  it("buttons, code and changes can be read", () => {
    expect(contrast("#ffffff", t["accent-fill"])).toBeGreaterThanOrEqual(4.5);
    for (const name of ["code-keyword", "code-string", "code-value", "code-name", "diff-add-fg", "diff-del-fg"]) {
      expect(contrast(t[name], t["code-bg"]), name).toBeGreaterThanOrEqual(4.5);
    }
  });
});

/** 7 to 1 is WCAG 2.2 level AAA for high-contrast mode. */
describe.each(["light", "dark"] as const)("text in the high-contrast %s theme", (theme) => {
  const t = colours(`[data-theme="${theme}"][data-contrast="high"]`);
  const surfaces = ["bg-canvas", "bg-surface", "bg-elevated", "bg-hover"];

  it.each(["text-primary", "text-secondary", "text-muted", "accent-text", "ok", "warn", "err"])(
    "%s meets WCAG AAA contrast on every background",
    (name) => {
      for (const surface of surfaces) {
        expect(contrast(t[name], t[surface]), `${name} on ${surface}`).toBeGreaterThanOrEqual(7.0);
      }
    },
  );

  it("buttons, code and changes meet WCAG AAA contrast", () => {
    expect(contrast("#ffffff", t["accent-fill"])).toBeGreaterThanOrEqual(7.0);
    for (const name of ["code-keyword", "code-string", "code-value", "code-name", "diff-add-fg", "diff-del-fg"]) {
      expect(contrast(t[name], t["code-bg"]), name).toBeGreaterThanOrEqual(7.0);
    }
  });
});
