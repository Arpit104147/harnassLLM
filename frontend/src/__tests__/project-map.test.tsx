import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { MapView } from "../api/client";
import { ProjectMap } from "../features/details/ProjectMap";
import { BOX, WIDTH, layout } from "../features/details/mapLayout";

const file = (path: string, parts = 3) => ({ path, parts });
const link = (source: string, target: string, times = 1) => ({ source, target, times });
const mower: MapView = {
  files: [file("game.js", 21), file("renderer.js", 16), file("shaders.js", 4), file("game.test.js", 1), file("package.json", 1)],
  links: [link("game.test.js", "game.js", 5), link("renderer.js", "game.js", 3), link("renderer.js", "shaders.js")],
  parts: [
    { name: "ir()", file: "game.js", line: 10, used: 4 },
    { name: "mul()", file: "renderer.js", line: 8, used: 3 },
    { name: "persp()", file: "renderer.js", line: 7, used: 0 },
  ],
  more_files: 0,
};

describe("where the files of a project are drawn", () => {
  const at = (view: MapView) => Object.fromEntries(layout(view).boxes.map((b) => [b.path, b]));

  it("puts a file above those it uses, and files without links at the end", () => {
    const y = at(mower);
    expect(y["renderer.js"].y).toBeLessThan(y["shaders.js"].y);
    expect(y["game.test.js"].y).toBeLessThan(y["game.js"].y);
    expect(y["package.json"].y).toBeGreaterThan(y["game.js"].y);
  });

  it("keeps every box in the picture and apart from the others, also with circles and many files", () => {
    const names = Array.from({ length: 12 }, (_, i) => `src/part${i}/index.ts`);
    const links = names.flatMap((n, i) => [link(n, names[(i + 1) % 12]), link(n, names[(i * 5 + 3) % 12])]).filter((l) => l.source !== l.target);
    const { boxes, arrows, height } = layout({ files: names.map((n) => file(n)), links, parts: [], more_files: 40 });
    expect(boxes).toHaveLength(12);
    expect(arrows).toHaveLength(links.length);
    expect(new Set(boxes.map((b) => b.name)).size).toBe(12); // index.ts alone would say nothing
    for (const a of boxes) {
      expect(a.x).toBeGreaterThanOrEqual(0);
      expect(a.x + BOX.width).toBeLessThanOrEqual(WIDTH);
      expect(a.y + BOX.height).toBeLessThan(height);
      for (const b of boxes) if (a !== b && a.y === b.y) expect(Math.abs(a.x - b.x)).toBeGreaterThan(BOX.width);
    }
  });
});

describe("the map of a project", () => {
  it("shows the parts that are used most, and everything about one file after a click", () => {
    const onOpenFile = vi.fn();
    render(<ProjectMap view={mower} onOpenFile={onOpenFile} />);
    const most = within(screen.getByRole("list", { name: "Most used parts" })).getAllByRole("listitem");
    expect(most.map((li) => li.textContent)).toEqual(["ir()game.jsused 4 times", "mul()renderer.jsused 3 times"]);

    const renderer = screen.getByRole("button", { name: "renderer.js, 16 parts" });
    fireEvent.keyDown(renderer, { key: "Enter" });
    expect(renderer).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText("Uses game.js (3 times), shaders.js (once). No other file uses it.")).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "Parts of renderer.js" })).getAllByRole("listitem")).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "Open file" }));
    expect(onOpenFile).toHaveBeenCalledWith("renderer.js");
    fireEvent.click(screen.getByRole("button", { name: "Show all" }));
    expect(screen.getByRole("list", { name: "Most used parts" })).toBeInTheDocument();
  });

  it("says that files are left out, and draws nothing without any", () => {
    const { container, rerender } = render(<ProjectMap view={{ ...mower, more_files: 1200 }} />);
    expect(screen.getByText("The 5 files with the most links. 1,200 more are not drawn.")).toBeInTheDocument();
    rerender(<ProjectMap view={{ files: [file("index.html", 0), file("a.js", 1)], links: [], parts: [], more_files: 0 }} />);
    expect(screen.getByRole("button", { name: "index.html, page" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "a.js, 1 part" })).toBeInTheDocument();
    rerender(<ProjectMap view={{ files: [], links: [], parts: [], more_files: 0 }} />);
    expect(container).toBeEmptyDOMElement();
  });
});
