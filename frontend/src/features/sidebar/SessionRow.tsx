import { useState } from "react";
import { Check, Trash2, X } from "lucide-react";
import type { SessionInfo } from "../../api/client";

/** What a chat is doing while its answer is in progress */
export type LiveStatus = "running" | "approval";

const STATUS_LABELS: Record<LiveStatus, string> = {
  running: "Answering",
  approval: "Waiting for your approval",
};

/** Delete button that asks once more before it acts. The focus follows the question. */
export function DeleteButton({
  what,
  onDelete,
}: {
  what: string;
  onDelete: () => Promise<void> | void;
}) {
  const [asking, setAsking] = useState<boolean | null>(null); // null: not asked yet
  const [busy, setBusy] = useState(false);
  if (!asking) {
    return (
      <button
        type="button"
        className="row-action"
        aria-label={`Delete ${what}`}
        title="Delete"
        autoFocus={asking === false}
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
        autoFocus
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
  progress,
  snippet,
  onSelect,
  onDelete,
}: {
  session: SessionInfo;
  active: boolean;
  status?: LiveStatus;
  /** How far its long job came, such as "2 of 8" */
  progress?: string;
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
      {progress && (
        <span className="job-progress" title={`${progress} tasks are finished`}>
          {progress}
        </span>
      )}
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
