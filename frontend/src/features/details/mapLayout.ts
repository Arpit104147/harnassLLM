import type { MapView } from "../../api/client";

export const WIDTH = 360;
export const BOX = { width: 112, height: 42 };
const PER_ROW = 3;
const GAP = { x: 12, y: 38 };

export interface Box {
  path: string;
  /** The name of the file, with its folder when two of them are called the same */
  name: string;
  parts: number;
  x: number;
  y: number;
}
export interface Arrow {
  source: string;
  target: string;
  times: number;
  path: string;
}

const baseName = (path: string) => path.slice(path.lastIndexOf("/") + 1);

/**
 * Which files stand above which: a file is above those it uses. When two use each other, the one that uses
 * more others comes first. Files without any link come last.
 */
function layers({ files = [], links = [] }: MapView): string[][] {
  const uses = (path: string) => links.reduce((n, l) => n + (l.source === path ? 1 : 0) - (l.target === path ? 1 : 0), 0);
  const linked = files.map((f) => f.path).filter((p) => links.some((l) => l.source === p || l.target === p));
  const order = [...linked].sort((a, b) => uses(b) - uses(a) || a.localeCompare(b));
  const depth = new Map(order.map((path) => [path, 0]));
  for (const [at, path] of order.entries()) {
    for (const link of links) {
      if (link.source === path && order.indexOf(link.target) > at) {
        depth.set(link.target, Math.max(depth.get(link.target)!, depth.get(path)! + 1));
      }
    }
  }
  const out: string[][] = [];
  for (const path of order) (out[depth.get(path)!] ??= []).push(path);
  const alone = files.map((f) => f.path).filter((p) => !linked.includes(p));
  return [...out.filter(Boolean), ...(alone.length ? [alone] : [])];
}

/** Where every file and every arrow is drawn. */
export function layout(view: MapView): { boxes: Box[]; arrows: Arrow[]; height: number } {
  const { files = [], links = [] } = view;
  const names = files.map((f) => baseName(f.path));
  const name = (path: string) =>
    names.filter((n) => n === baseName(path)).length > 1 ? path.split("/").slice(-2).join("/") : baseName(path);
  const place = new Map<string, Box>();
  let y = 6;
  for (const layer of layers(view)) {
    // Close to what is above it, so that few arrows cross
    const middle = (path: string) => {
      const above = links.filter((l) => l.target === path && place.has(l.source)).map((l) => place.get(l.source)!.x);
      return above.length ? above.reduce((a, b) => a + b, 0) / above.length : WIDTH / 2;
    };
    const sorted = [...layer].sort((a, b) => middle(a) - middle(b));
    for (let from = 0; from < sorted.length; from += PER_ROW) {
      const row = sorted.slice(from, from + PER_ROW);
      const left = (WIDTH - row.length * BOX.width - (row.length - 1) * GAP.x) / 2;
      for (const [idx, path] of row.entries()) {
        const parts = files.find((f) => f.path === path)!.parts;
        place.set(path, { path, name: name(path), parts, x: left + idx * (BOX.width + GAP.x), y });
      }
      y += BOX.height + GAP.y;
    }
  }
  // Arrows that end at the same file end beside each other
  const ends = new Map<string, number>();
  const arrows = links.flatMap((link) => {
    const [a, b] = [place.get(link.source), place.get(link.target)];
    if (!a || !b) return [];
    const others = links.filter((l) => l.target === link.target).length;
    const nth = ends.get(link.target) ?? 0;
    ends.set(link.target, nth + 1);
    const x1 = a.x + BOX.width / 2;
    const x2 = b.x + BOX.width / 2 + Math.max(-40, Math.min(40, (nth - (others - 1) / 2) * 14));
    const down = b.y > a.y;
    const y1 = down || a.y === b.y ? a.y + BOX.height : a.y;
    const y2 = down ? b.y - 3 : b.y + BOX.height + 3;
    const bend = a.y === b.y ? 26 : down ? 22 : -22;
    const back = a.y === b.y ? 26 : down ? -22 : 22;
    return [{ ...link, path: `M${x1} ${y1} C${x1} ${y1 + bend} ${x2} ${y2 + back} ${x2} ${y2}` }];
  });
  // An arrow between two files of the last row hangs below them
  const last = y - GAP.y - BOX.height;
  const hangs = links.some((l) => place.get(l.source)?.y === last && place.get(l.target)?.y === last);
  return { boxes: [...place.values()], arrows, height: y - GAP.y + (hangs ? 26 : 6) };
}
