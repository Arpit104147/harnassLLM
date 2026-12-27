import { BookOpen, ChevronDown, X } from "lucide-react";
import type { SkillDocument, SkillTry } from "../../api/client";
import { useMenu } from "../../components/Menu";
import { SkillName, skillTitle } from "../skills/SkillName";

export type SkillMatch = SkillTry["chosen"][number];

/** The skills that go along with a message. Several share one chip, and its menu shows each of them. */
export function SkillChips({
  shown,
  skills,
  byHand,
  onLeaveOut,
}: {
  shown: SkillMatch[];
  skills: SkillDocument[];
  /** The user chose them, so there is no reason to show */
  byHand: boolean;
  onLeaveOut: (name: string) => void;
}) {
  const { open, setOpen, close, rootRef, buttonRef, onKeyDown } = useMenu();
  if (shown.length === 0) return null;
  const why = (s: SkillMatch) =>
    byHand ? "You chose this skill for your next message" : `This skill fits: ${s.reasons.join(", ")}`;
  const [first, ...more] = shown;
  if (more.length === 0) {
    return (
      <span
        className="chip skill-chip"
        title={`${skillTitle(first.name, skills)} (/${first.name}). ${why(first)}. It adds ${first.tokens} tokens.`}
      >
        <BookOpen size={14} />
        <span>
          <SkillName name={first.name} skills={skills} />
        </span>
        <button
          type="button"
          aria-label={`Send without the skill ${skillTitle(first.name, skills)}`}
          onClick={() => onLeaveOut(first.name)}
        >
          <X size={13} />
        </button>
      </span>
    );
  }
  const tokens = shown.reduce((sum, s) => sum + s.tokens, 0);
  return (
    <div className="permission-menu skill-menu" ref={rootRef} onKeyDown={onKeyDown}>
      <button
        ref={buttonRef}
        type="button"
        className="chip skill-chip"
        aria-haspopup="dialog"
        aria-expanded={open}
        title={`${shown.map((s) => skillTitle(s.name, skills)).join(", ")}. Click to see why, or to leave one out.`}
        onClick={() => (open ? close() : setOpen(true))}
      >
        <BookOpen size={14} />
        <span>{shown.length} skills</span>
        <ChevronDown size={13} />
      </button>
      {open && (
        <div className="menu" role="dialog" aria-label="Skills for this message">
          <ul className="skill-picks">
            {shown.map((s) => (
              <li key={s.name}>
                <span>
                  <SkillName name={s.name} skills={skills} />
                  <small>{byHand ? "You chose it" : `Because of: ${s.reasons.join(", ")}`}</small>
                </span>
                <button
                  type="button"
                  className="ghost-btn"
                  aria-label={`Leave out ${skillTitle(s.name, skills)}`}
                  title="Leave it out"
                  onClick={() => onLeaveOut(s.name)}
                >
                  <X size={14} />
                </button>
              </li>
            ))}
          </ul>
          <div className="menu-line" />
          <p className="menu-text">
            Together {tokens} tokens. Type / to choose skills yourself. How many there can be is in Settings, General.
          </p>
        </div>
      )}
    </div>
  );
}
