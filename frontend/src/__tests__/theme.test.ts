import { describe, expect, it } from "vitest";
import LOOKS from "../styles/looks.css?raw";
import CSS from "../styles/theme.css?raw";
import { LOOK_IDS } from "../utils/appearance";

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
const DESIGNS = (["light", "dark"] as const).flatMap((theme) =>
  LOOK_IDS.flatMap((look: string) =>
    (look === "rooms" ? ["chat", "research", "code", "models", "editor"] : [""]).map((room) => ({
      name: [look, room, theme].filter(Boolean).join(", "),
      look,
      theme,
      room,
    })),
  ),
);

/** All values of a design, put together in the order in which the page does it. */
function valuesOf({ look, theme, room }: (typeof DESIGNS)[number]): Record<string, string> {
  const values: Record<string, string> = colours(`[data-theme="${theme}"]`);
  for (const [, selectors, body] of LOOKS.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const fits = selectors.split(",").some((s) => {
      const asked = [...s.matchAll(/\[data-(look|theme|room)="(\w+)"\]/g)].map((m) => [m[1], m[2]]);
      const has: Record<string, string> = { look, theme, room };
      return asked.length > 0 && asked.every(([key, value]) => has[key] === value);
    });
    if (!fits) continue;
    for (const [, key, value] of body.matchAll(/--([\w-]+):\s*([^;]+);/g)) values[key] = value;
  }
  return values;
}

it("reads the values of every design, and not only those of Paper", () => {
  const grounds = DESIGNS.map((d) => valuesOf(d)).map((t) => `${t.rail} ${t["accent-fill"]}`);
  expect(new Set(grounds).size).toBe(DESIGNS.length);
  expect(DESIGNS).toHaveLength(24); // eight designs, one of them with five rooms, in light and dark
});

describe.each(DESIGNS)("text in $name", (design) => {
  const t = valuesOf(design);
  const surfaces = ["bg-canvas", "bg-surface", "bg-elevated", "bg-hover", "bubble"];

  it("can be read on the bar with the screens and on buttons", () => {
    for (const [text, ground] of [["rail-ink", "rail"], ["rail-ink-2", "rail"], ["on-accent", "accent-fill"]]) {
      expect(contrast(t[text], t[ground]), `${text} on ${ground}`).toBeGreaterThanOrEqual(4.5);
    }
    // A sign needs 3 to 1
    for (const surface of surfaces.slice(0, 3)) expect(contrast(t.core, t[surface])).toBeGreaterThanOrEqual(3);
  });

  it.each(["text-primary", "text-secondary", "text-muted", "accent-text", "ok", "warn", "err"])(
    "%s can be read on every background",
    (name) => {
      for (const surface of surfaces) {
        expect(contrast(t[name], t[surface]), `${name} on ${surface}`).toBeGreaterThanOrEqual(4.5);
      }
    },
  );

  it("buttons, code and changes can be read", () => {
    for (const name of ["code-keyword", "code-string", "code-value", "code-name", "diff-add-fg", "diff-del-fg"]) {
      expect(contrast(t[name], t["code-bg"]), name).toBeGreaterThanOrEqual(4.5);
    }
  });
});

/** Glass lets the coloured light behind it through, so its text stands on a mix of both. */
describe.each(["light", "dark"] as const)("text on the panels of Glass, %s", (theme) => {
  const t = valuesOf({ name: "", look: "glass", theme, room: "" });
  const parts = (hex: string) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));

  it.each(["panel", "panel-list", "panel-rail"])("can be read on %s wherever the light falls", (panel) => {
    const [r, g, b, alpha] = t[panel].match(/[\d.]+/g)!.map(Number);
    const lights = t.frame.match(/#[0-9a-f]{6}/g)!;
    expect(lights).toHaveLength(4);
    for (const light of lights) {
      const mixed = parts(light).map((c, i) => Math.round(c * (1 - alpha) + [r, g, b][i] * alpha));
      const ground = `#${mixed.map((c) => c.toString(16).padStart(2, "0")).join("")}`;
      const words = panel === "panel-rail" ? ["rail-ink", "rail-ink-2"] : ["text-primary", "text-secondary", "text-muted", "accent-text"];
      for (const name of words) expect(contrast(t[name], ground), `${name} on ${light}`).toBeGreaterThanOrEqual(4.5);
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
