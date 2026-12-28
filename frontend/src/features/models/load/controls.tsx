import { type ReactNode, useEffect, useId, useRef, useState } from "react";
import { CircleHelp, Undo2 } from "lucide-react";
import { useFloating } from "../../../components/useFloating";

/** The "?" behind a name, with a sentence or two about the setting. */
function Help({ name, text }: { name: string; text: string }) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement | null>(null);
  const note = useRef<HTMLSpanElement | null>(null);
  const style = useFloating(button, note, open, () => setOpen(false));
  return (
    <span className="lw-help">
      <button
        ref={button}
        type="button"
        aria-label={`Help: ${name}`}
        aria-describedby={open ? id : undefined}
        onPointerEnter={() => setOpen(true)}
        onPointerLeave={() => setOpen(false)}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onClick={() => setOpen(true)}
        onKeyDown={(e) => {
          if (e.key !== "Escape" || !open) return;
          e.preventDefault();
          e.stopPropagation();
          setOpen(false);
        }}
      >
        <CircleHelp size={15} aria-hidden="true" />
      </button>
      {open && (
        <span ref={note} id={id} role="tooltip" className="lw-note" style={style}>
          {text}
        </span>
      )}
    </span>
  );
}

/**
 * One setting: its name with help, tick and pill on one line, the control at the right edge, and
 * below what needs the full width.
 */
export function Row({
  setting,
  name,
  help,
  text,
  tick,
  experimental = false,
  changed = false,
  onReset,
  right,
  children,
}: {
  /** Which setting this is, for tests and styles */
  setting: string;
  name: string;
  help?: string;
  /** A sentence under the name */
  text?: ReactNode;
  tick?: { on: boolean; set: (on: boolean) => void };
  experimental?: boolean;
  changed?: boolean;
  onReset?: () => void;
  right?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <div className={`lw-row ${changed ? "changed" : ""}`} data-setting={setting}>
      <div className="lw-line">
        {/* One run of text, so that a long name wraps and what belongs to it follows its last word */}
        <span className="lw-label">
          <span className="lw-name">{name}</span>
          {help && <Help name={name} text={help} />}
          {tick && (
            <input
              type="checkbox"
              className="lw-tick"
              aria-label={`Set ${name}`}
              checked={tick.on}
              onChange={(e) => tick.set(e.target.checked)}
            />
          )}
          {experimental && <span className="lw-pill">Experimental</span>}
          {changed && (
            <>
              <span className="changed-dot" role="img" aria-label="Changed" title="Changed" />
              {onReset && (
                <button
                  type="button"
                  className="lw-reset"
                  aria-label={`Back to standard for ${name}`}
                  title="Back to standard"
                  onClick={onReset}
                >
                  <Undo2 size={13} />
                </button>
              )}
            </>
          )}
        </span>
        {right}
      </div>
      {text && <p className="lw-text">{text}</p>}
      {children}
    </div>
  );
}

export function Switch({ label, on, onChange }: { label: string; on: boolean; onChange: (on: boolean) => void }) {
  return (
    <button
      type="button"
      role="switch"
      aria-label={label}
      aria-checked={on}
      className={`switch ${on ? "on" : ""}`}
      onClick={() => onChange(!on)}
    />
  );
}

/**
 * A number, or the word for "left to the engine". Every number that is allowed counts while it is
 * typed; leaving the field puts one that is too small or too large right.
 */
export function NumberField({
  label,
  value,
  auto = "Auto",
  min,
  max,
  decimals = false,
  grouped = false,
  focus = false,
  onChange,
}: {
  label: string;
  value: number | null;
  auto?: string;
  min: number;
  max?: number;
  decimals?: boolean;
  /** Written as 1,000,000. Without the commas, nobody sees whether that is a hundred thousand */
  grouped?: boolean;
  focus?: boolean;
  onChange: (value: number | null) => void;
}) {
  const write = (number: number | null) =>
    number === null ? auto : grouped ? number.toLocaleString("en-US") : String(number);
  const shown = write(value);
  const [text, setText] = useState(shown);
  const typed = useRef(false);
  useEffect(() => {
    if (!typed.current) setText(shown);
  }, [shown]);
  const read = (words: string) => {
    const number = Number(words.replace(/[,\s]/g, ""));
    if (!words.trim() || !Number.isFinite(number)) return null;
    return decimals ? number : Math.round(number);
  };
  const finish = () => {
    if (!typed.current) return;
    typed.current = false;
    const number = read(text);
    const next = number === null ? value : Math.min(max ?? Infinity, Math.max(min, number));
    setText(write(next));
    if (next !== value) onChange(next);
  };
  return (
    <input
      type="text"
      inputMode="decimal"
      className="lw-field"
      aria-label={label}
      autoFocus={focus}
      value={text}
      onFocus={(e) => e.target.select()}
      onChange={(e) => {
        typed.current = true;
        setText(e.target.value);
        const number = read(e.target.value);
        if (number !== null && number >= min && number <= (max ?? Infinity)) onChange(number);
      }}
      onBlur={finish}
      onKeyDown={(e) => e.key === "Enter" && finish()}
    />
  );
}

/** A text over the full width, which shows the standard one while nothing else was typed. */
export function TextField({
  label,
  value,
  standard = "",
  placeholder,
  onChange,
}: {
  label: string;
  value: string;
  standard?: string;
  placeholder?: string;
  onChange: (value: string) => void;
}) {
  const [text, setText] = useState<string | null>(null);
  return (
    <input
      type="text"
      className="lw-field wide"
      aria-label={label}
      placeholder={placeholder ?? standard}
      spellCheck={false}
      value={text ?? (value || standard)}
      onChange={(e) => {
        setText(e.target.value);
        onChange(e.target.value === standard ? "" : e.target.value);
      }}
      onBlur={() => setText(null)}
    />
  );
}

export interface Scale {
  /** How many steps the slider has */
  steps: number;
  toStep: (value: number) => number;
  toValue: (step: number) => number;
  /** Where an arrow key goes, if one step of the slider is too fine to change the value */
  nudge?: (value: number, by: 1 | -1) => number;
}

export const even = (min: number, max: number): Scale => ({
  steps: Math.max(0, max - min),
  toStep: (value) => value - min,
  toValue: (step) => min + step,
});

/**
 * Small values get as much room as large ones: each doubling is equally long. `unit` is what the values are rounded
 * to, for a long slider by how large they are.
 */
export function doubling(min: number, max: number, unit: number | ((value: number) => number)): Scale {
  const steps = 1000;
  const span = Math.log(max / min) || 1;
  const unitAt = typeof unit === "number" ? () => unit : unit;
  return {
    steps,
    toStep: (value) => Math.round((Math.log(Math.max(min, value) / min) / span) * steps),
    toValue: (step) => {
      if (step >= steps) return max;
      const exact = min * Math.exp((step / steps) * span);
      return Math.min(max, Math.max(min, Math.round(exact / unitAt(exact)) * unitAt(exact)));
    },
    nudge: (value, by) => {
      const size = unitAt(by > 0 ? value : value - 1);
      const next = (by > 0 ? Math.floor(value / size) + 1 : Math.ceil(value / size) - 1) * size;
      return Math.min(max, Math.max(Math.min(min, value), next));
    },
  };
}

/**
 * A number with a slider below it. While the slider moves only this part is drawn again; the value
 * is passed on when it is let go.
 */
export function SliderSetting({
  label,
  value,
  knob,
  auto = "Auto",
  min,
  max,
  scale,
  unit = "",
  unset = false,
  grouped = false,
  text,
  row,
  onChange,
}: {
  label: string;
  value: number | null;
  /** Where the knob stands while the value is left to the engine */
  knob: number;
  auto?: string;
  min: number;
  max: number;
  scale: Scale;
  unit?: string;
  /** While the value is left to the engine, the knob stands for no number */
  unset?: boolean;
  grouped?: boolean;
  text?: ReactNode;
  row: Omit<Parameters<typeof Row>[0], "name" | "right" | "children" | "text">;
  onChange: (value: number | null) => void;
}) {
  const [dragged, setDragged] = useState<number | null>(null);
  const moving = useRef<number | null>(null);
  const shown = dragged ?? value;
  const step = scale.toStep(shown ?? knob);
  const done = () => {
    const next = moving.current;
    moving.current = null;
    setDragged(null);
    if (next !== null) onChange(next);
  };
  const share = scale.steps ? (step / scale.steps) * 100 : 100;
  return (
    <Row
      {...row}
      name={label}
      text={text}
      right={
        <NumberField label={label} value={shown} auto={auto} min={min} max={max} grouped={grouped} onChange={onChange} />
      }
    >
      <div className={`lw-slider ${shown === null ? (unset ? "auto unset" : "auto") : ""}`}>
        <span className="lw-track">
          <span style={{ width: `${share}%` }} />
        </span>
        <input
          type="range"
          aria-label={`${label} slider`}
          aria-valuetext={shown === null ? auto : `${shown.toLocaleString("en-US")}${unit}`}
          min={0}
          max={scale.steps}
          value={step}
          onChange={(e) => {
            moving.current = scale.toValue(Number(e.target.value));
            setDragged(moving.current);
          }}
          onKeyDown={(e) => {
            const by = ({ ArrowRight: 1, ArrowUp: 1, ArrowLeft: -1, ArrowDown: -1 } as const)[e.key as "ArrowUp"];
            if (!by || !scale.nudge) return;
            e.preventDefault();
            moving.current = scale.nudge(moving.current ?? value ?? knob, by);
            setDragged(moving.current);
          }}
          onPointerUp={done}
          onPointerCancel={done}
          onKeyUp={done}
          onBlur={done}
        />
      </div>
    </Row>
  );
}
