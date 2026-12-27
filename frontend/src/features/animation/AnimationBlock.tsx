import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, Maximize2, Minimize2, Pause, Play } from "lucide-react";
import { Board } from "./Board";
import { isNew } from "./arrival";
import { iconFor } from "./icons";
import { type AnimationData, boardAt, readAnimation } from "./scene";
import { Stage } from "./Stage";
import "./animation.css";

/** Time to look and to read a sentence. Many steps of the same kind go faster */
const timeFor = (say: string, total: number) => (2_200 + say.length * 48) * (total > 12 ? 0.6 : 1);
const SPEEDS = [1, 1.5, 2, 0.5];
/** So many parts of the bar can still be hit with a mouse. Above it, there is a slider */
const MOST_PARTS = 16;
const calm = () => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;

/** A finished answer moves to another place of the page. There, the player goes on where it was, until then */
let last = { title: "", at: 0, playing: false, speed: 1, large: false, until: 0 };

function Player({ data }: { data: AnimationData }) {
  const total = data.steps.length;
  const unfinished = data.ready < total;
  const [before] = useState(() => (!unfinished && last.title === data.title && Date.now() < last.until ? last : null));
  const [at, setAt] = useState(before?.at ?? 0);
  // Made just now: it plays once by itself. One from before waits for the reader
  const [playing, setPlaying] = useState(() => before?.playing ?? ((unfinished || isNew()) && !calm()));
  const [large, setLarge] = useState(before?.large ?? false);
  const [speed, setSpeed] = useState(before?.speed ?? 1);
  const root = useRef<HTMLElement | null>(null);
  const ready = Math.max(1, data.ready);
  const step = Math.min(at, ready - 1);

  useEffect(() => {
    if (!playing) return;
    if (step >= total - 1) return setPlaying(false);
    if (step + 1 >= ready) return; // the next one is still being drawn
    const timer = window.setTimeout(() => setAt(step + 1), timeFor(data.steps[step].say, total) / speed);
    return () => window.clearTimeout(timer);
  }, [playing, step, ready, total, data.steps, speed]);
  const [until, setUntil] = useState(0);
  useEffect(() => setUntil(unfinished ? Infinity : Date.now() + 1_500), [unfinished]);
  useEffect(() => {
    last = { title: data.title, at: step, playing, speed, large, until };
  }, [data.title, step, playing, speed, large, until]);
  const now = data.steps[step];
  const items = useMemo(() => (now.put ? boardAt(data, step) : null), [data, step, now]);

  const go = (to: number) => {
    setPlaying(false);
    setAt(Math.min(Math.max(to, 0), ready - 1));
  };
  return (
    <figure
      ref={root}
      className={large ? "animation large" : "animation"}
      tabIndex={0}
      aria-label={`Animation: ${data.title}`}
      onKeyDown={(e) => {
        if (e.key === "ArrowRight") go(step + 1);
        else if (e.key === "ArrowLeft") go(step - 1);
        else if (e.key === "Escape" && large) setLarge(false);
        else return;
        e.preventDefault();
        e.stopPropagation();
      }}
    >
      <header>
        <strong>{now.title}</strong>
        <span className="grow" />
        <small>{data.title}</small>
        <button type="button" className="ghost-btn" aria-label={large ? "Smaller" : "Larger"} title={large ? "Smaller (Esc)" : "Larger"} onClick={() => setLarge(!large)}>
          {large ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
        </button>
      </header>
      {items ? (
        <Board items={items} height={data.height ?? 300} label={`${now.title}. ${now.say}`} step={step} still={calm()} />
      ) : data.places.length > 0 ? (
        <Stage data={data} step={step} still={calm()} />
      ) : (
        <div className="stage-wait" role="status">Choosing what to draw…</div>
      )}
      {!items && data.things.length > 0 && (
        <ul className="legend">
          {data.things.map((t) => {
            const Icon = iconFor(t.picture);
            return <li key={t.name}><Icon size={13} /> {t.name}</li>;
          })}
        </ul>
      )}
      <p aria-live="polite">{now.say}</p>
      <div className="animation-steps">
        <button type="button" className="ghost-btn" aria-label="Back" title="Back" disabled={step === 0} onClick={() => go(step - 1)}>
          <ChevronLeft size={16} />
        </button>
        <button
          type="button"
          className="ghost-btn"
          aria-label={playing ? "Pause" : "Play"}
          title={playing ? "Pause" : "Play"}
          onClick={() => {
            if (!playing && step === total - 1) setAt(0);
            setPlaying(!playing);
          }}
        >
          {playing ? <Pause size={16} /> : <Play size={16} />}
        </button>
        <button type="button" className="ghost-btn" aria-label="Next" title="Next" disabled={step >= ready - 1} onClick={() => go(step + 1)}>
          <ChevronRight size={16} />
        </button>
        <button type="button" className="ghost-btn speed" aria-label={`Speed ${speed}`} title="Speed" onClick={() => setSpeed(SPEEDS[(SPEEDS.indexOf(speed) + 1) % SPEEDS.length])}>
          {speed}×
        </button>
        {total > MOST_PARTS && (
          <input type="range" aria-label="Step" min={1} max={total} value={step + 1} aria-valuetext={`Step ${step + 1} of ${total}: ${now.title}`} onChange={(e) => go(Number(e.target.value) - 1)} />
        )}
        {total <= MOST_PARTS && data.steps.map((s, idx) => (
          <button
            key={idx}
            type="button"
            className={`part ${idx < step ? "seen" : idx === step ? "now" : ""}`}
            aria-label={`Step ${idx + 1}: ${s.title}`}
            aria-current={idx === step ? "step" : undefined}
            title={s.title}
            disabled={idx >= ready}
            onClick={() => go(idx)}
          />
        ))}
        <span className="count">{step + 1} / {total}</span>
      </div>
    </figure>
  );
}

/** The player of an `animation` block. It stays where it is while the app draws more steps. */
export function AnimationBlock({ code }: { code: string }) {
  const data = useMemo(() => readAnimation(code), [code]);
  return data ? <Player data={data} /> : <p className="muted">This animation cannot be read.</p>;
}
