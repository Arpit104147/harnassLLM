import { useState } from "react";
import { Check, Trash2, X } from "lucide-react";
import type { SessionInfo } from "../../api/client";

/** What a chat is doing while its answer is in progress */
export type LiveStatus = "running" | "approval";

const STATUS_LABELS: Record<LiveStatus, string> = {
  running: "Answering",
  approval: "Waiting for your approval",
};

/** Delete button that asks once more before it acts. */
export function DeleteButton({
  what,
  onDelete,
}: {
  what: string;
  onDelete: () => Promise<void> | void;
}) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  if (!asking) {
    return (
      <button
        type="button"
        className="row-action"
        aria-label={`Delete ${what}`}
        title="Delete"
        onClick={() => setAsking(true)}
      >
        <Trash2 size={13} />
      </button>
    );
  }
  return (
    <span className="row-confirm">
      <button
        type="button"
        className="danger"
        disabled={busy}
        aria-label={`Confirm delete ${what}`}
        onClick={() => {
          setBusy(true);
          void Promise.resolve(onDelete()).finally(() => {
            setBusy(false);
            setAsking(false);
          });
        }}
      >
        <Check size={12} />
        Delete
      </button>
      <button
        type="button"
        disabled={busy}
        aria-label={`Keep ${what}`}
        onClick={() => setAsking(false)}
      >
        <X size={12} />
      </button>
    </span>
  );
}

export function SessionRow({
  session,
  active,
  status,
  snippet,
  onSelect,
  onDelete,
}: {
  session: SessionInfo;
  active: boolean;
  status?: LiveStatus;
  snippet?: string;
  onSelect: () => void;
  onDelete: () => Promise<void> | void;
}) {
  const title = session.title || "Untitled";
  return (
    <div className={`session-row ${active ? "active" : ""}`}>
      <button
        type="button"
        className="session-open"
        aria-current={active ? "page" : undefined}
        title={title}
        onClick={onSelect}
      >
        <span className="session-title">{title}</span>
        {snippet && <span className="session-snippet">{snippet}</span>}
      </button>
      {status && (
        <span
          className={`live-dot ${status}`}
          role="img"
          aria-label={STATUS_LABELS[status]}
          title={STATUS_LABELS[status]}
        />
      )}
      <DeleteButton what={title} onDelete={onDelete} />
    </div>
  );
}
