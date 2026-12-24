import { type ReactNode, useEffect, useState } from "react";
import { ChevronLeft, ChevronRight, Pause, Play } from "lucide-react";
import type { Step } from "./steps/types";

const PAUSE_MS = 1400;

/** Show one step at a time. Nothing moves before the reader presses a button. */
export function Player<T>({ steps, draw }: { steps: Step<T>[]; draw: (step: Step<T>) => ReactNode }) {
  const [at, setAt] = useState(0);
  const [playing, setPlaying] = useState(false);
  const last = steps.length - 1;
  const current = Math.min(at, last);

  useEffect(() => {
    if (!playing) return;
    if (current >= last) return setPlaying(false);
    const timer = window.setTimeout(() => setAt(current + 1), PAUSE_MS);
    return () => window.clearTimeout(timer);
  }, [playing, current, last]);

  const go = (to: number) => {
    setPlaying(false);
    setAt(to);
  };
  return (
    <>
      {draw(steps[current])}
      {last > 0 && (
        <>
          <p className="picture-say" aria-live="polite">
            {steps[current].say}
          </p>
          <div className="picture-steps">
            <button type="button" className="ghost-btn" aria-label="Back" title="Back" disabled={current === 0} onClick={() => go(current - 1)}>
              <ChevronLeft size={16} />
            </button>
            <button
              type="button"
              className="ghost-btn"
              aria-label={playing ? "Pause" : "Play"}
              title={playing ? "Pause" : "Play"}
              onClick={() => {
                if (!playing && current === last) setAt(0);
                setPlaying(!playing);
              }}
            >
              {playing ? <Pause size={16} /> : <Play size={16} />}
            </button>
            <button type="button" className="ghost-btn" aria-label="Next" title="Next" disabled={current === last} onClick={() => go(current + 1)}>
              <ChevronRight size={16} />
            </button>
            <span className="picture-count">
              {current + 1} of {steps.length}
            </span>
          </div>
        </>
      )}
    </>
  );
}
