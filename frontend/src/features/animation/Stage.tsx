import { useId } from "react";
import { iconFor } from "./icons";
import { type AnimationData, BOX, type Spot, TRAY, boxAt, curve, isTray, layOut, sceneAt } from "./scene";

const points = (...all: [number, number][]) => all.map((p) => p.join(",")).join(" ");
const middle = (spot: Spot) => spot.x + (spot.width + TRAY.dx) / 2;

interface PlaceProps {
  spot: Spot;
  picture: string;
  size: number;
  beside: boolean;
  tray: boolean;
  /** Boxes stand in front of it */
  full: boolean;
}

/** What stands behind the boxes: what the place is, big, and the inner walls of a tray or a round platform. */
function PlaceBack({ spot, picture, size, beside, tray, full }: PlaceProps) {
  const { x, y, width: w } = spot;
  const { dx, dy, front } = TRAY;
  const Icon = iconFor(picture);
  const at = beside ? { x: x - size - 26, y: y - size / 2 + 12 } : { x: middle(spot) - size / 2, y: y - size - (tray ? 38 : 4) };
  // On a platform the picture makes room when something comes
  const lift = !tray && !beside && full ? -44 : 0;
  return (
    <g className="place-back">
      {tray ? (
        <>
          <Icon {...at} width={size} height={size} strokeWidth={1} className="place-picture" />
          <polygon className="inside" points={points([x + dx, y - dy], [x + w + dx, y - dy], [x + w + dx, y + front - dy], [x + dx, y + front - dy])} />
          <polygon className="inside deep" points={points([x, y], [x + dx, y - dy], [x + dx, y + front - dy], [x, y + front])} />
        </>
      ) : (
        <>
          <path className="platform" d={`M${middle(spot) - w / 2} ${y + 14}v12a${w / 2} 20 0 0 0 ${w} 0v-12z`} />
          <ellipse className="platform top" cx={middle(spot)} cy={y + 14} rx={w / 2} ry={20} />
          <g className="lift" style={{ transform: `translateY(${lift}px)` }}>
            <Icon {...at} width={size} height={size} strokeWidth={1.2} className="place-picture main" />
          </g>
        </>
      )}
    </g>
  );
}

/** The front with the name, which hides the feet of the boxes in a tray. */
function PlaceFront({ spot, name, value, marked, tray }: { spot: Spot; name: string; value?: string; marked: boolean; tray: boolean }) {
  const { x, y, width: w } = spot;
  const { dx, dy, front } = TRAY;
  const share = value?.endsWith("%") ? Number.parseInt(value, 10) / 100 : null;
  const left = tray ? x + 8 : middle(spot) - 55;
  const long = tray ? w - 16 : 110;
  const down = tray ? y + front - 9 : y + 72;
  const letters = `${name} ${value ?? ""}`.trim().length * 7.8;
  return (
    <g className={marked ? "place-front marked" : "place-front"}>
      {tray && (
        <>
          <polygon className="side" points={points([x + w, y], [x + w + dx, y - dy], [x + w + dx, y + front - dy], [x + w, y + front])} />
          <rect className="face" x={x} y={y} width={w} height={front} />
        </>
      )}
      {share !== null && (
        <g className="gauge">
          <rect x={left} y={down} width={long} height={4} rx={2} />
          <rect className="level" x={left} y={down} height={4} rx={2} style={{ width: long * share }} />
        </g>
      )}
      <text x={tray ? x + w / 2 : middle(spot)} y={tray ? y + (share !== null ? 23 : 28) : y + 64} textAnchor="middle" textLength={letters > w - 10 ? w - 10 : undefined} lengthAdjust="spacingAndGlyphs">
        {name}
        {value && <tspan className="amount"> {value}</tspan>}
      </text>
    </g>
  );
}

function Box({ picture, active }: { picture: string; active: boolean }) {
  const Icon = iconFor(picture);
  const { width: w, height: h, dx, dy } = BOX;
  return (
    <g className={active ? "box active" : "box"}>
      <polygon className="top" points={points([0, 0], [dx, -dy], [w + dx, -dy], [w, 0])} />
      <polygon className="side" points={points([w, 0], [w + dx, -dy], [w + dx, h - dy], [w, h])} />
      <rect className="face" width={w} height={h} />
      <Icon x={w / 2 - 14} y={9} width={28} height={28} strokeWidth={1.7} />
    </g>
  );
}

function Label({ x, y, words, number }: { x: number; y: number; words: string; number?: number }) {
  const width = words.length * 6.7 + (number ? 40 : 24);
  return (
    <g className="label" transform={`translate(${Math.min(Math.max(x - width / 2, 4), 756 - width)} ${y})`}>
      <rect width={width} height={24} rx={12} />
      {number && (
        <>
          <circle cx={13} cy={12} r={8} />
          <text className="number" x={13} y={16} textAnchor="middle">{number}</text>
        </>
      )}
      <text x={(width + (number ? 20 : 0)) / 2} y={16.5} textAnchor="middle">{words}</text>
    </g>
  );
}

/** One picture of the animation. Between two of them the boxes move, because each keeps its place in the page. */
export function Stage({ data, step, still }: { data: AnimationData; step: number; still?: boolean }) {
  const id = useId();
  const scene = sceneAt(data, step);
  const { width, height, spots, picture, beside } = layOut(data.places.length, data.shape);
  const trays = data.places.map((p) => isTray(p.picture));
  const indexOf = (name: string | null) => data.places.findIndex((p) => p.name === name);
  const pictureOf = (thing: string) => data.things.find((t) => t.name === thing)?.picture ?? "box";
  const marked = new Set(scene.marks.map((m) => m.what));
  const boxes = [...scene.pieces]
    .sort((a, b) => a.id.localeCompare(b.id))
    .map((piece) => {
      const spot = spots[indexOf(piece.place)];
      const mates = scene.pieces.filter((other) => other.seen && other.place === piece.place);
      const at = spot ? boxAt(spot, Math.max(0, mates.indexOf(piece)), Math.max(1, mates.length)) : { x: width / 2 - 27, y: 2 };
      return { piece, at, here: piece.seen && Boolean(spot) };
    });
  const last = (thing: string) => boxes.filter((b) => b.here && b.piece.thing === thing).pop();
  const said = scene.marks.map((mark, idx) => ({ ...mark, number: scene.marks.length > 1 ? idx + 1 : undefined }));
  const round = data.shape === "circle" && spots.length > 2;
  const heart: [number, number] = [380, 300];
  const center = (spot: Spot): [number, number] => [middle(spot), spot.y - 14];
  return (
    <svg className={still ? "stage still" : "stage"} viewBox={`0 0 ${width} ${height}`} role="img" aria-label={`${data.steps[step].title}. ${data.steps[step].say}`}>
      <defs>
        <marker id={`${id}tip`} viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
          <path d="M0 0 10 5 0 10z" className="tip" />
        </marker>
        <marker id={`${id}way`} viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M0 0 10 5 0 10z" className="way-tip" />
        </marker>
      </defs>
      {round && spots.map((spot, i) => {
        const [a, b] = [center(spot), center(spots[(i + 1) % spots.length])];
        const bend = [0, 1].map((k) => heart[k] + ((a[k] + b[k]) / 2 - heart[k]) * 1.75) as [number, number];
        return <path key={i} className="way" d={curve(a, bend, b, 0.3, 0.7).path} markerEnd={`url(#${id}way)`} />;
      })}
      {data.places.map((p, i) => <PlaceBack key={p.name} spot={spots[i]} picture={p.picture} size={picture} beside={beside} tray={trays[i]} full={boxes.some((b) => b.here && b.piece.place === p.name)} />)}
      {boxes.map(({ piece, at, here }) => {
        const active = here && (scene.moved.has(piece.id) || marked.has(piece.thing));
        return (
          <g key={piece.id} className={here ? "mover" : "mover away"} style={{ transform: `translate(${at.x}px, ${at.y}px)` }}>
            <g key={scene.moved.has(piece.id) ? `hop${step}` : "still"} className={scene.moved.has(piece.id) ? "hop" : undefined}>
              <title>{piece.thing}</title>
              <Box picture={pictureOf(piece.thing)} active={active} />
            </g>
          </g>
        );
      })}
      {data.places.map((p, i) => <PlaceFront key={p.name} spot={spots[i]} name={p.name} value={scene.values.get(p.name)} marked={marked.has(p.name)} tray={trays[i]} />)}
      {scene.sends.map((send, idx) => {
        const [from, to] = [spots[indexOf(send.what)], spots[indexOf(send.to)]];
        if (!from || !to) return null;
        // Around the outside in a tower, through the middle of a circle, and else over the top
        const line = beside
          ? curve([from.x + from.width + 34, from.y + 8], [from.x + from.width + 120 + idx * 24, (from.y + to.y) / 2], [to.x + to.width + 34, to.y + 8])
          : round
            ? curve(center(from), heart, center(to), 0.26, 0.74)
            : curve([middle(from), from.y - 128], [(middle(from) + middle(to)) / 2, 30 + idx * 40], [middle(to), to.y - 128]);
        return (
          <g key={`${step}-${idx}`} className="send">
            <path d={line.path} markerEnd={`url(#${id}tip)`} />
            <circle r={7} cx={still ? line.middle[0] : 0} cy={still ? line.middle[1] : 0}>
              {!still && <animateMotion dur="1.8s" repeatCount="indefinite" path={line.path} />}
            </circle>
            {send.words && <Label x={line.middle[0] + (beside ? 50 : 0)} y={Math.max(4, line.middle[1] - (beside ? 12 : 36))} words={send.words} />}
          </g>
        );
      })}
      {said.map((mark, idx) => {
        const place = indexOf(mark.what);
        const spot = spots[place];
        if (spot) return <Label key={idx} x={middle(spot) - (trays[place] ? 14 : 0)} y={spot.y + (trays[place] ? 58 : 82)} words={mark.words} number={mark.number} />;
        const box = last(mark.what);
        return box ? <Label key={idx} x={box.at.x + 32} y={box.at.y - 40} words={mark.words} number={mark.number} /> : null;
      })}
    </svg>
  );
}
