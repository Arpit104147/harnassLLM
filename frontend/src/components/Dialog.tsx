import { type ReactNode, useLayoutEffect, useRef } from "react";
import { X } from "lucide-react";

/**
 * A window over the app. The browser's own dialog keeps the focus inside, closes with Escape
 * wherever the focus is, and gives it back afterwards. `data-focus` marks where typing starts.
 */
export function Dialog({
  title,
  onClose,
  size = "medium",
  hideTitle = false,
  children,
}: {
  title: string;
  onClose: () => void;
  size?: "small" | "medium" | "large" | "load";
  hideTitle?: boolean;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement | null>(null);
  useLayoutEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    dialog.showModal();
    (dialog.querySelector<HTMLElement>("[data-focus]") ?? dialog).focus();
    return () => dialog.close();
  }, []);

  return (
    <dialog
      ref={ref}
      className={`dialog ${size}`}
      aria-label={title}
      tabIndex={-1}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      onPointerDown={(e) => {
        if (e.target === e.currentTarget) onClose(); // the area around the window
      }}
    >
      <div className="dialog-window">
        {!hideTitle && (
          <header className="dialog-head">
            <h2>{title}</h2>
            <button type="button" className="ghost-btn" aria-label={`Close ${title}`} onClick={onClose}>
              <X size={16} />
            </button>
          </header>
        )}
        {children}
      </div>
    </dialog>
  );
}
