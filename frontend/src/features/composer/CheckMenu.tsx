import { ChevronDown, ListChecks } from "lucide-react";
import { Choice, useMenu } from "../../components/Menu";
import { CHECK_LEVELS, type CheckLevel } from "../settings/checkLevels";

/** Chooses how carefully the work of the next messages is checked. Nothing chosen: as in the settings */
export function CheckMenu({ level, onChange }: { level: CheckLevel | ""; onChange: (level: CheckLevel | "") => void }) {
  const { open, setOpen, close, rootRef, buttonRef, onKeyDown } = useMenu();
  const label = CHECK_LEVELS.find((l) => l.id === level)?.label;
  const choose = (next: CheckLevel | "") => {
    onChange(next);
    close();
  };
  return (
    <div className="permission-menu check-menu" ref={rootRef} onKeyDown={onKeyDown}>
      <button
        ref={buttonRef}
        type="button"
        className="chip"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={label ? `Checks: ${label}` : "Checks: your usual level"}
        title="How carefully the app checks the work, apart from how long the model thinks"
        onClick={() => (open ? close() : setOpen(true))}
      >
        <ListChecks size={14} />
        <span>{label ?? "Checks"}</span>
        <ChevronDown size={13} />
      </button>
      {open && (
        <div className="menu" role="menu" aria-label="Checks">
          <Choice tall checked={level === ""} onChoose={() => choose("")}>
            As in the settings
            <small>Settings, General</small>
          </Choice>
          {CHECK_LEVELS.map((l) => (
            <Choice key={l.id} tall checked={l.id === level} onChoose={() => choose(l.id)}>
              {l.label}
              <small>{l.hint}</small>
            </Choice>
          ))}
        </div>
      )}
    </div>
  );
}
