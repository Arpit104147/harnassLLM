import type { ReactNode } from "react";
import { Brain, Eye, Hammer, Zap } from "lucide-react";
import type { LibraryItem, MemoryEstimate } from "../../api/client";

export function formatBytes(bytes: number): string {
  const gb = bytes / 1e9;
  return gb >= 0.1 ? `${gb.toFixed(1)} GB` : `${Math.round(bytes / 1e6)} MB`;
}

/** What a model can do, as small signs with an explanation. */
export function Abilities({ model }: { model: LibraryItem }) {
  const signs: [boolean, typeof Eye, string][] = [
    [Boolean(model.vision_path), Eye, "Understands pictures"],
    [model.tools, Hammer, "Can use tools"],
    [Object.keys(model.thinking.levels).length > 0, Brain, "Can think first"],
    [model.mtp, Zap, "MTP: can guess ahead with layers of its own"],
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
}: {
  memory: MemoryEstimate | null;
  error: string | null;
}) {
  if (error) return <p className="error-text memory-note">{error}</p>;
  if (!memory) return <p className="hint memory-note">Working out the memory it needs…</p>;
  const whole = Math.max(memory.available, memory.total);
  const share = (bytes: number) => `${(bytes / whole) * 100}%`;
  return (
    <div className="memory">
      <div className="field-row">
        <strong>Memory needed</strong>
        <span className="grow" />
        <span>{formatBytes(memory.total)}</span>
        <span className="muted">of {formatBytes(memory.available)} free</span>
      </div>
      <div className={`memory-track ${memory.fits ? "" : "over"}`} aria-hidden="true">
        <span className="memory-gpu" style={{ width: share(memory.gpu) }} />
        <span className="memory-rest" style={{ width: share(memory.computer + memory.vision) }} />
      </div>
      <p className={memory.fits ? "hint" : "error-text memory-note"}>
        {memory.fits
          ? `${formatBytes(memory.gpu)} for the graphics chip. Worked out by the engine.`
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
