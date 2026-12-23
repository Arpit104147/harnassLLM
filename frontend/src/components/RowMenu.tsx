import { type ReactNode, useRef } from "react";
import { useMenu } from "../../components/Menu";
import { useFloating } from "../../components/useFloating";

export interface RowAction {
  label: string;
  run: () => void;
}

/** The "…" of a row in the list. Nothing here moves or deletes a file. */
export function RowMenu({ label, icon, actions }: { label: string; icon: ReactNode; actions: RowAction[] }) {
  const { open, setOpen, close, rootRef, buttonRef, onKeyDown } = useMenu();
  const list = useRef<HTMLDivElement | null>(null);
  const style = useFloating(buttonRef, list, open, () => setOpen(false));
  return (
    <div className="row-menu" ref={rootRef} onKeyDown={onKeyDown}>
      <button
        ref={buttonRef}
        type="button"
        className="row-button"
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => (open ? close() : setOpen(true))}
      >
        {icon}
      </button>
      {open && (
        <div ref={list} className="menu floating" role="menu" aria-label={label} style={style}>
          {actions.map((action) => (
            <button
              key={action.label}
              type="button"
              role="menuitem"
              className="menu-item"
              onClick={() => {
                close();
                action.run();
              }}
            >
              <span className="menu-label">{action.label}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
