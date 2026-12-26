import { Dialog } from "./Dialog";

/** In-app confirmation modal replacing native `window.confirm()`. */
export function ConfirmDialog({
  title,
  message,
  confirmLabel = "Confirm",
  cancelLabel = "Cancel",
  danger = false,
  busy = false,
  onConfirm,
  onCancel,
}: {
  title: string;
  message: string;
  confirmLabel?: string;
  cancelLabel?: string;
  danger?: boolean;
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <Dialog title={title} size="small" onClose={onCancel}>
      <div className="dialog-body">
        <p className="confirm-message">{message}</p>
      </div>
      <footer className="dialog-foot">
        <button type="button" className="btn plain" disabled={busy} onClick={onCancel}>
          {cancelLabel}
        </button>
        <button
          type="button"
          className={`btn ${danger ? "danger" : "primary"}`}
          data-focus
          disabled={busy}
          onClick={onConfirm}
        >
          {confirmLabel}
        </button>
      </footer>
    </Dialog>
  );
}
