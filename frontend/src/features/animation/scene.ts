/** What the app checked and sends: places, things in them, and what changes with every step. */
export interface Change {
  do: "move" | "copy" | "turn" | "remove" | "send" | "value" | "mark";
  what: string;
  to: string;
  words: string;
}
/** Something on the drawing board, where the app has calculated every place, see `animation_board.py`. */
export interface Item {
  kind: "box" | "dot" | "line" | "text" | "path" | "icon" | "pointer" | "mover";
  x?: number;
  y?: number;
  w?: number;
  h?: number;
  r?: number;
  x2?: number;
  y2?: number;
  text?: string;
  tone?: string;
  size?: number;
  align?: "left" | "right";
  round?: number;
  points?: [number, number][];
  seconds?: number;
  /** A rope from here to what moves */
  anchor?: [number, number];
  picture?: string;
  bold?: boolean;
  deep?: boolean;
  /** The text stands at the foot of a bar */
  foot?: boolean;
  arrow?: boolean;
  dash?: boolean;
  area?: boolean;
  /** In front of dots and boxes */
  over?: boolean;
  up?: boolean;
}
export interface Step {
  title: string;
  say: string;
  changes: Change[];
  /** On a drawing board instead of places: what is new or different there, and what is gone */
  put?: Record<string, Item>;
  gone?: string[];
}
export interface AnimationData {
  title: string;
  shape: "row" | "circle" | "tower";
  places: { name: string; picture: string }[];
  things: { name: string; picture: string; start: string }[];
  steps: Step[];
  /** So many steps are drawn. The others are still being thought up */
  ready: number;
  /** Of the drawing board */
  height?: number;
}

export function readAnimation(code: string): AnimationData | null {
  try {
    const found = JSON.parse(code) as AnimationData;
    const good = Array.isArray(found.steps) && found.steps.length > 0 && Array.isArray(found.places) && Array.isArray(found.things);
    return good ? found : null;
  } catch {
    return null;
  }
}

const BLOCK_RE = /```animation\n(\{.*\})\n```/g;
/** What an animation says, to copy it as text. */
export const asText = (text: string) =>
  text.replace(BLOCK_RE, (block, code: string) => {
    const data = readAnimation(code);
    return data ? [data.title, "", ...data.steps.map((s, n) => `${n + 1}. ${s.title}: ${s.say}`)].join("\n") : block;
  });

/** Everything on the drawing board after a step, by name. */
export function boardAt(data: AnimationData, step: number): Map<string, Item> {
  const items = new Map<string, Item>();
  for (const { put, gone } of data.steps.slice(0, step + 1)) {
    for (const name of gone ?? []) items.delete(name);
    for (const [name, item] of Object.entries(put ?? {})) items.set(name, item);
  }
  return items;
}

/** One box on the stage. A thing can have several. Before it is seen, it waits where it will come from. */
export interface Piece {
  id: string;
  thing: string;
  place: string | null;
  seen: boolean;
}

/** Play all steps once. The first entry is the picture before them. The app does the same in `animation.py`. */
function play(data: AnimationData): Piece[][] {
  let now: Piece[] = data.things
    .filter((t) => t.start !== "nowhere")
    .map((t) => ({ id: `${t.name}#0`, thing: t.name, place: t.start, seen: true }));
  const pictures = [now];
  const origin = new Map<string, string | null>();
  for (const { changes } of data.steps) {
    now = now.map((piece) => ({ ...piece }));
    const seen = (thing: string) => now.filter((piece) => piece.thing === thing && piece.seen);
    const appear = (thing: string, place: string | null, from: string | null) => {
      const id = `${thing}#${now.filter((piece) => piece.thing === thing).length}`;
      origin.set(id, from);
      now.push({ id, thing, place, seen: true });
    };
    for (const { do: what, what: thing, to } of changes) {
      const all = seen(thing);
      const last = all[all.length - 1];
      if (what === "move") {
        const other = all.filter((piece) => piece.place !== to).pop();
        if (other) other.place = to;
        else if (!last) appear(thing, to, null);
      } else if (what === "copy") appear(thing, to, last?.place ?? null);
      else if (what === "turn" && last) {
        last.seen = false;
        appear(to, last.place, last.place);
      } else if (what === "remove") for (const piece of all) piece.seen = false;
    }
    pictures.push(now);
  }
  // Every box is there from the beginning, so that it can come from somewhere
  return pictures.map((picture) => {
    const known = new Set(picture.map((piece) => piece.id));
    const later = now.filter((piece) => !known.has(piece.id));
    return [...picture, ...later.map((piece) => ({ ...piece, place: origin.get(piece.id) ?? null, seen: false }))];
  });
}

/** The picture after a step: every box, how much is where, and what the step points at. */
export interface Scene {
  pieces: Piece[];
  values: Map<string, string>;
  marks: Change[];
  sends: Change[];
  /** Boxes that came, or went to another place, with this step */
  moved: Set<string>;
}

export function sceneAt(data: AnimationData, step: number): Scene {
  const pictures = play(data);
  const [before, pieces] = [pictures[step], pictures[step + 1]];
  const values = new Map<string, string>();
  for (const { changes } of data.steps.slice(0, step + 1)) {
    for (const change of changes) if (change.do === "value") values.set(change.what, change.words);
  }
  const now = data.steps[step]?.changes ?? [];
  const changed = (piece: Piece) => {
    const old = before.find((b) => b.id === piece.id);
    return piece.seen && (!old?.seen || old.place !== piece.place);
  };
  return {
    pieces,
    values,
    marks: now.filter((c) => c.do === "mark" || (["move", "copy", "remove"].includes(c.do) && c.words)),
    sends: now.filter((c) => c.do === "send"),
    moved: new Set(pieces.filter(changed).map((piece) => piece.id)),
  };
}

/** What holds things is drawn as an open tray. Everything else stands on a round platform. */
const HOLDS = new Set(
  "box bag list database disk memory folder cart truck house shop factory bank school hospital window browser document book calendar chip battery network router".split(" "),
);
export const isTray = (picture: string) => HOLDS.has(picture);

export const TRAY = { front: 44, dx: 28, dy: 20 };
export const BOX = { width: 54, height: 60, dx: 10, dy: 8 };
export interface Spot {
  x: number;
  y: number;
  width: number;
}

export interface Layout {
  width: number;
  height: number;
  spots: Spot[];
  /** Size of the big picture of a place, and whether it stands beside the place instead of behind it */
  picture: number;
  beside: boolean;
}

/** Where the places are: `y` is the upper edge of the front of a tray. */
export function layOut(count: number, shape: AnimationData["shape"]): Layout {
  const width = 760;
  if (shape === "tower" && count > 1) {
    const spots = Array.from({ length: count }, (_, i) => ({ x: 214, y: 78 + i * 128, width: 300 }));
    return { width, height: 78 + (count - 1) * 128 + 106, spots, picture: 74, beside: true };
  }
  if (shape === "circle" && count > 2) {
    const tray = count > 3 ? 160 : 186;
    const spots = Array.from({ length: count }, (_, i) => {
      const angle = -Math.PI / 2 + (i * 2 * Math.PI) / count;
      return { x: 380 - tray / 2 - 12 + Math.cos(angle) * 262, y: 318 + Math.sin(angle) * 178, width: tray };
    });
    return { width, height: 606, spots, picture: 84, beside: false };
  }
  const gap = count > 3 ? 30 : 56;
  const tray = Math.min(300, (width - 56 - gap * (count - 1)) / Math.max(1, count));
  const from = (width - TRAY.dx - tray * count - gap * (count - 1)) / 2;
  const spots = Array.from({ length: count }, (_, i) => ({ x: from + i * (tray + gap), y: 222, width: tray }));
  return { width, height: 334, spots, picture: Math.min(108, tray * 0.8), beside: false };
}

type Point = [number, number];
/** A bent line from one point to another as a path, or only the part between two shares of it. */
export function curve(a: Point, bend: Point, b: Point, from = 0, to = 1): { path: string; middle: Point } {
  const at = (t: number): Point => [0, 1].map((k) => (1 - t) ** 2 * a[k] + 2 * t * (1 - t) * bend[k] + t ** 2 * b[k]) as Point;
  const all = Array.from({ length: 15 }, (_, i) => at(from + ((to - from) * i) / 14));
  return { path: `M${all.map((p) => p.map((v) => v.toFixed(1)).join(" ")).join("L")}`, middle: at((from + to) / 2) };
}

/** Where a box stands in its tray. The boxes behind stand a little higher and further right. */
export function boxAt(spot: Spot, index: number, count: number): { x: number; y: number } {
  const columns = Math.max(1, Math.min(4, Math.floor((spot.width - 12) / (BOX.width + 8))));
  const row = Math.floor(index / columns);
  const inRow = Math.min(columns, count - row * columns);
  const used = inRow * BOX.width + (inRow - 1) * 8;
  return {
    x: spot.x + (spot.width - used) / 2 + (index % columns) * (BOX.width + 8) + row * 10,
    y: spot.y + 14 - BOX.height - row * 28,
  };
}
