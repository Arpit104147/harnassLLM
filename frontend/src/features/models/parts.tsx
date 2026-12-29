import type { ReactNode } from "react";
import { Brain, Eye, Hammer, Zap } from "lucide-react";
import type { MemoryEstimate, ThinkingControl } from "../../api/client";

export function formatBytes(bytes: number): string {
  const gb = bytes / 1e9;
  return gb >= 0.1 ? `${gb.toFixed(1)} GB` : `${Math.round(bytes / 1e6)} MB`;
}

/** For small models, where "0.2 GB" would say too little. */
export function formatMegabytes(bytes: number): string {
  return bytes >= 1e9 ? formatBytes(bytes) : `${Math.round(bytes / 1e6)} MB`;
}

/** Seconds in words that are easy to read: "about 9 min" does not need to be exact. */
export function formatDuration(seconds: number): string {
  if (seconds < 60) return `${Math.max(1, Math.round(seconds))} s`;
  const minutes = Math.round(seconds / 60);
  return minutes < 100 ? `${minutes} min` : `${(minutes / 60).toFixed(1)} h`;
}

const UNITS: [Intl.RelativeTimeFormatUnit, number][] = [
  ["year", 365 * 24 * 3600],
  ["month", 30 * 24 * 3600],
  ["day", 24 * 3600],
  ["hour", 3600],
];
const AGE = new Intl.RelativeTimeFormat("en", { numeric: "auto" });

/** How long ago something was, such as "3 days ago". */
export function formatAge(date: string, now = Date.now()): string {
  const seconds = (now - new Date(date).getTime()) / 1000;
  if (!Number.isFinite(seconds)) return "";
  const [unit, size] = UNITS.find(([, length]) => seconds >= length) ?? ["hour", 3600];
  return AGE.format(-Math.floor(Math.max(0, seconds) / size), unit);
}

interface AbilitiesOfModel {
  vision_path?: string | null;
  vision?: boolean;
  tools: boolean | null;
  /** The levels are known for a model on disk. Before the download it is only yes or no */
  thinking: Pick<ThinkingControl, "levels"> | boolean | null;
  mtp?: boolean;
}

/** What a model can do, as small signs with an explanation. */
export function Abilities({ model }: { model: AbilitiesOfModel }) {
  const { thinking } = model;
  const thinks = typeof thinking === "object" ? Object.keys(thinking?.levels ?? {}).length > 0 : thinking;
  const signs: [boolean, typeof Eye, string][] = [
    [Boolean(model.vision_path || model.vision), Eye, "Understands pictures"],
    [Boolean(model.tools), Hammer, "Can use tools"],
    [thinks, Brain, "Can think first"],
    [Boolean(model.mtp), Zap, "MTP: can guess ahead with layers of its own"],
  ];
  return (
    <span className="abilities">
      {signs.map(([has, Icon, title]) =>
        has ? (
          <span key={title} role="img" aria-label={title} title={title}>
            <Icon size={14} />
          </span>
        ) : null,
      )}
    </span>
  );
}

/** The memory a model needs, against what is free. */
export function MemoryBar({
  memory,
  error,
  mapped = false,
}: {
  memory: MemoryEstimate | null;
  error: string | null;
  /** The file is read from the disk as needed, so a model larger than the memory still runs */
  mapped?: boolean;
}) {
  if (error) return <p className="error-text memory-note">{error}</p>;
  if (!memory) return <p className="hint memory-note">Working out the memory it needs…</p>;
  const whole = Math.max(memory.available, memory.total);
  const share = (bytes: number) => `${(bytes / whole) * 100}%`;
  const over = !memory.fits && !mapped;
  return (
    <div className="memory">
      <div className="field-row">
        <strong>Memory needed</strong>
        <span className="grow" />
        <span>{formatBytes(memory.total)}</span>
        <span className="muted">of {formatBytes(memory.available)} free</span>
      </div>
      <div className={`memory-track ${over ? "over" : ""}`} aria-hidden="true">
        <span className="memory-gpu" style={{ width: share(memory.gpu) }} />
        <span className="memory-rest" style={{ width: share(memory.computer + memory.vision) }} />
      </div>
      <p className={over ? "error-text memory-note" : "hint"}>
        {memory.fits
          ? `${formatBytes(memory.gpu)} for the graphics chip. Worked out by the engine.`
          : mapped
            ? "Bigger than the free memory. It is read from the disk while it answers, which is slow."
            : "This does not fit. Choose a smaller context, or close other programs."}
      </p>
    </div>
  );
}

/** Name and explanation on the left, control on the right. */
export function SettingRow({
  label,
  hint,
  changed,
  button = false,
  children,
}: {
  label: string;
  hint?: string;
  changed?: boolean;
  /** A button has a name of its own, so it must not sit inside a label */
  button?: boolean;
  children: ReactNode;
}) {
  const Row = button ? "div" : "label";
  return (
    <Row className={`setting ${changed ? "changed" : ""}`}>
      <span className="setting-name">
        {label}
        {hint && <small>{hint}</small>}
      </span>
      {children}
    </Row>
  );
}
