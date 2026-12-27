import { ChevronDown, Globe, Layers, Target } from "lucide-react";
import { Choice, useMenu } from "../../components/Menu";
import type { Depth, WebChoice } from "../../api/client";
import type { Aim } from "./report";

export interface Choices {
  aim: Aim | "auto";
  web: WebChoice;
  depth: Depth;
}

const AIM: [Choices["aim"], string, string][] = [
  ["auto", "Automatic", "The app tells from your question"],
  ["find", "Find out", "Looks up the parts of a question"],
  ["solve", "Solve a problem", "Two ways, the app does the arithmetic"],
  ["compare", "Compare papers", "One table of what up to 20 papers say"],
  ["discover", "Find new ideas", "Gaps, ideas, and whether they exist already"],
];
const WEB: [WebChoice, string, string][] = [
  ["auto", "Automatic", "Searches when the model is not sure"],
  ["always", "Always", "Searches for every part"],
  ["never", "Never", "Only what the model knows"],
];
const DEPTH: [Depth, string, string][] = [
  ["short", "Short", "Fewer parts and pages, faster"],
  ["thorough", "Thorough", "More parts and pages, takes longer"],
];

function Pick<T extends string>({
  name,
  icon,
  before,
  options,
  value,
  onChange,
}: {
  name: string;
  icon: React.ReactNode;
  /** Said on the button in front of the chosen option */
  before: string;
  options: [T, string, string][];
  value: T;
  onChange: (value: T) => void;
}) {
  const { open, setOpen, close, rootRef, buttonRef, onKeyDown } = useMenu();
  const label = options.find(([id]) => id === value)?.[1];
  return (
    <div className="permission-menu" ref={rootRef} onKeyDown={onKeyDown}>
      <button
        ref={buttonRef}
        type="button"
        className="chip"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`${name}: ${label}`}
        onClick={() => (open ? close() : setOpen(true))}
      >
        {icon}
        <span>
          <span className="before">{before}</span>
          {label}
        </span>
        <ChevronDown size={13} />
      </button>
      {open && (
        <div className="menu" role="menu" aria-label={name}>
          {options.map(([id, title, hint]) => (
            <Choice
              key={id}
              tall
              checked={id === value}
              onChoose={() => {
                onChange(id);
                close();
              }}
            >
              {title}
              <small>{hint}</small>
            </Choice>
          ))}
        </div>
      )}
    </div>
  );
}

/** How the research that the next message starts should work. */
export function ResearchChoices({ value, onChange }: { value: Choices; onChange: (value: Choices) => void }) {
  return (
    <>
      <Pick
        name="Aim"
        before="Aim: "
        icon={<Target size={14} />}
        options={AIM}
        value={value.aim}
        onChange={(aim) => onChange({ ...value, aim })}
      />
      <Pick
        name="Web"
        before="Web: "
        icon={<Globe size={14} />}
        options={WEB}
        value={value.web}
        onChange={(web) => onChange({ ...value, web })}
      />
      <Pick
        name="Length"
        before=""
        icon={<Layers size={14} />}
        options={DEPTH}
        value={value.depth}
        onChange={(depth) => onChange({ ...value, depth })}
      />
    </>
  );
}
