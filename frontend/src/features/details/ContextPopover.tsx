import { type RefObject, useEffect, useRef } from "react";
import { createPortal } from "react-dom";
import type { TelemetryEventData } from "../../api/client";
import { useFloating } from "../../components/useFloating";
import { contextUse } from "../../utils/models";

const SLICES = [
  ["system_tokens", "System prompt", "system"],
  ["tools_tokens", "Tools", "tools"],
  ["notes_tokens", "Notes and summary", "notes"],
  ["skills_tokens", "Skills", "skills"],
  ["files_tokens", "Attached files", "files"],
  ["history_tokens", "Chat history", "history"],
] as const;

export function ContextPopover({
  anchor,
  telemetry,
  limit,
  away,
  open,
  onClose,
  onDetails,
}: {
  anchor: RefObject<HTMLElement | null>;
  telemetry: TelemetryEventData | null;
  /** From how many tokens on the chat is shortened */
  limit: number;
  /** The model runs at a service on the internet. What that keeps in its memory is not known here */
  away?: boolean;
  open: boolean;
  onClose: () => void;
  onDetails: () => void;
}) {
  const ref = useRef<HTMLDivElement | null>(null);
  const style = useFloating(anchor, ref, open, onClose);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
        anchor.current?.focus();
      }
    };
    const onDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (ref.current?.contains(target) || anchor.current?.contains(target)) return;
      onClose();
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("mousedown", onDown);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("mousedown", onDown);
    };
  }, [open, onClose, anchor]);

  if (!open) return null;
  const use = contextUse(telemetry, limit);
  const b = telemetry?.context_breakdown ?? null;
  const denom = Math.max(1, use.limit);
  const rows = b
    ? SLICES.map(([key, label, cls]) => ({ label, cls, tokens: b[key] ?? 0 })).filter((r) => r.tokens > 0)
    : [];
  const freeTokens = b ? Math.max(0, b.free_tokens) : Math.max(0, use.limit - use.used);

  return createPortal(
    <div
      ref={ref}
      className="context-popover floating"
      role="dialog"
      aria-label="Context breakdown"
      style={style}
    >
      <div className="context-popover-head">
        <strong>Context usage</strong>
        <span className="muted">
          {use.used.toLocaleString()} / {use.limit.toLocaleString()} tokens ({use.percent}%)
        </span>
      </div>
      {b ? (
        <>
          <div className="context-bar" role="img" aria-label={`Context breakdown: ${use.percent}% used`}>
            {rows.map((r) => (
              <span
                key={r.cls}
                className={`context-bar-seg ${r.cls}`}
                style={{ width: `${Math.max(1, (r.tokens / denom) * 100)}%` }}
                title={`${r.label}: ${r.tokens.toLocaleString()} tokens`}
              />
            ))}
          </div>
          <ul className="context-legend">
            {rows.map((r) => (
              <li key={r.cls}>
                <span className={`context-dot ${r.cls}`} aria-hidden="true" />
                <span className="context-legend-label">{r.label}</span>
                <span className="muted">
                  {r.tokens.toLocaleString()} ({Math.round((r.tokens / denom) * 100)}%)
                </span>
              </li>
            ))}
            <li>
              <span className="context-dot free" aria-hidden="true" />
              <span className="context-legend-label">Free headroom</span>
              <span className="muted">
                {freeTokens.toLocaleString()} ({Math.round((freeTokens / denom) * 100)}%)
              </span>
            </li>
          </ul>
        </>
      ) : (
        <p className="hint context-fallback">
          {use.used.toLocaleString()} tokens used ({use.percent}%). Detailed slice breakdown appears after the next reply.
        </p>
      )}
      <div className="context-popover-foot">
        {away ? <span /> : <span className="muted">KV cache: {telemetry?.kv_cache_status ?? "Cold"}</span>}
        <button
          type="button"
          className="btn small plain"
          onClick={() => {
            onClose();
            onDetails();
          }}
        >
          View full details
        </button>
      </div>
    </div>,
    document.body,
  );
}
