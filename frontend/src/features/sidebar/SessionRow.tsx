import { useRef, useState } from "react";
import { Check, Ellipsis, Pin, Trash2, X } from "lucide-react";
import type { SessionInfo } from "../../api/client";
import { RowMenu } from "../../components/RowMenu";

/** What a chat is doing while its answer is in progress */
export type LiveStatus = "running" | "approval";

const STATUS_LABELS: Record<LiveStatus, string> = {
  running: "Answering",
  approval: "Waiting for your approval",
};

const CLOCK = new Intl.DateTimeFormat([], { hour: "2-digit", minute: "2-digit", hour12: false });
const TWO_DAYS_MS = 48 * 3600 * 1000;

/** The time of the last message. Older chats stand under their day, which says enough. */
function timeOf(session: SessionInfo): string {
  const at = new Date(session.updated_at ?? session.created_at ?? "");
  const age = Date.now() - at.getTime();
  return age >= 0 && age < TWO_DAYS_MS ? CLOCK.format(at) : "";
}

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

/** The name of a conversation while it is changed. Enter and a click elsewhere keep it, Escape does not. */
function NameField({ title, onDone }: { title: string; onDone: (name: string) => void }) {
  const ended = useRef(false);
  const end = (name: string) => {
    if (ended.current) return; // the field also loses the keyboard when it goes away
    ended.current = true;
    onDone(name.trim() || title);
  };
  return (
    <input
      className="session-name"
      aria-label={`New name for ${title}`}
      autoFocus
      maxLength={200}
      defaultValue={title}
      onFocus={(e) => e.target.select()}
      onBlur={(e) => end(e.target.value)}
      onKeyDown={(e) => {
        if (e.key === "Enter") end(e.currentTarget.value);
        if (e.key !== "Escape") return;
        e.preventDefault(); // or it would also stop the answer
        end(title);
      }}
    />
  );
}

export function SessionRow({
  session,
  active,
  status,
  progress,
  snippet,
  onSelect,
  onLabel,
  onDelete,
}: {
  session: SessionInfo;
  active: boolean;
  status?: LiveStatus;
  /** How far its long job came, such as "2 of 8" */
  progress?: string;
  snippet?: string;
  onSelect: () => void;
  onLabel: (patch: { title?: string; pinned?: boolean }) => void;
  onDelete: () => Promise<void> | void;
}) {
  const [renaming, setRenaming] = useState<boolean | null>(null); // null: not renamed yet
  const title = session.title || "Untitled";
  const time = session.chat_only && !progress && !snippet ? timeOf(session) : "";
  if (renaming) {
    return (
      <div className="session-row active">
        <NameField
          title={title}
          onDone={(name) => {
            setRenaming(false);
            if (name !== title) onLabel({ title: name });
          }}
        />
      </div>
    );
  }
  return (
    <div className={`session-row ${active ? "active" : ""}`}>
      <button
        type="button"
        className="session-open"
        aria-current={active ? "page" : undefined}
        title={title}
        autoFocus={renaming === false}
        onClick={onSelect}
      >
        <span className="session-title">
          {session.pinned && <Pin className="pin" size={11} role="img" aria-label="Pinned" />}
          {title}
        </span>
        {snippet && <span className="session-snippet">{snippet}</span>}
      </button>
      {progress && (
        <span className="job-progress" title={`${progress} tasks are finished`}>
          {progress}
        </span>
      )}
      {time && !status && (
        <time className="row-time" aria-hidden="true">
          {time}
        </time>
      )}
      {status && (
        <span
          className={`live-dot ${status}`}
          role="img"
          aria-label={STATUS_LABELS[status]}
          title={STATUS_LABELS[status]}
        />
      )}
      <span className="row-tools">
        <RowMenu
          label={`More for ${title}`}
          icon={<Ellipsis size={14} />}
          actions={[
            { label: "Rename", run: () => setRenaming(true) },
            { label: session.pinned ? "Unpin" : "Pin", run: () => onLabel({ pinned: !session.pinned }) },
          ]}
        />
        <DeleteButton what={title} onDelete={onDelete} />
      </span>
    </div>
  );
}
