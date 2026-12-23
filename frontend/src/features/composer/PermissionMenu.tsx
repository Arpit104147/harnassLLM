import { ChevronDown, Eye, FilePen, ShieldAlert, ShieldCheck } from "lucide-react";
import type { TerminalMode } from "../../api/client";
import { Choice, useMenu } from "../../components/Menu";
import { ALWAYS_SAFE, PERMISSIONS } from "../../utils/permissions";

const ICONS: Record<TerminalMode, typeof Eye> = {
  advanced: ShieldCheck,
  accept_edits: FilePen,
  bypass: ShieldAlert,
  basic: Eye,
};

/** Chooses what the model may do without asking. Counts from the next step on, also while it works. */
export function PermissionMenu({
  mode,
  onChange,
}: {
  mode: TerminalMode;
  onChange: (mode: TerminalMode) => void;
}) {
  const { open, setOpen, close, rootRef, buttonRef, onKeyDown } = useMenu();
  const Icon = ICONS[mode];
  const label = PERMISSIONS.find((p) => p.id === mode)?.label;
  return (
    <div className="permission-menu" ref={rootRef} onKeyDown={onKeyDown}>
      <button
        ref={buttonRef}
        type="button"
        className={`chip ${mode === "bypass" ? "careful" : ""}`}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`Permissions: ${label}`}
        title="What the model may do without asking"
        onClick={() => (open ? close() : setOpen(true))}
      >
        <Icon size={14} />
        <span>{label}</span>
        <ChevronDown size={13} />
      </button>
      {open && (
        <div className="menu" role="menu" aria-label="Permissions">
          {PERMISSIONS.map((p) => (
            <Choice
              key={p.id}
              tall
              checked={p.id === mode}
              onChoose={() => {
                onChange(p.id);
                close();
              }}
            >
              {p.label}
              <small>{p.hint}</small>
            </Choice>
          ))}
          <div className="menu-line" />
          <p className="menu-text">{ALWAYS_SAFE}</p>
        </div>
      )}
    </div>
  );
}
