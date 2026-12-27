import { BookOpen, Boxes, Code2, FilePen, MessageCircle, Microscope, Moon, Settings, Sun } from "lucide-react";
import { BrandMark, type ModelState } from "../../components/BrandMark";
import type { Screen } from "./Sidebar";

/** In the order of the keys Ctrl+1 to Ctrl+5 */
export const SCREENS: [Screen, string, typeof Code2][] = [
  ["chat", "Chat", MessageCircle],
  ["research", "Research", Microscope],
  ["code", "Code", Code2],
  ["models", "Models", Boxes],
  ["editor", "Editor", FilePen],
];

export interface RailProps {
  screen: Screen;
  onChangeScreen: (screen: Screen) => void;
  /** What the logo shows about the model */
  model?: { state: ModelState; share?: number; title: string };
  skillsOpen: boolean;
  onOpenSkills: () => void;
  onOpenSettings: () => void;
  theme: "light" | "dark";
  onToggleTheme: () => void;
  /** Set when the user gave a name */
  user: { full: string; initials: string } | null;
  onOpenProfile: () => void;
}

/** The bar at the left edge: the five screens, and at the bottom what belongs to all of them. */
export function Rail(props: RailProps) {
  const other = props.theme === "light" ? "dark" : "light";
  return (
    <div className="rail">
      <BrandMark state="off" title="harnassLLM" {...props.model} />
      <div
        className="rail-group"
        role="tablist"
        aria-label="Mode"
        aria-orientation="vertical"
        onKeyDown={(e) => {
          const step = { ArrowUp: -1, ArrowLeft: -1, ArrowDown: 1, ArrowRight: 1 }[e.key];
          const at = SCREENS.findIndex(([value]) => value === props.screen);
          if (!step || at < 0) return;
          e.preventDefault();
          const next = (at + step + SCREENS.length) % SCREENS.length;
          props.onChangeScreen(SCREENS[next][0]);
          e.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]')[next]?.focus();
        }}
      >
        {SCREENS.map(([value, label, Icon], at) => (
          <button
            key={value}
            type="button"
            role="tab"
            className="rail-item"
            aria-selected={props.screen === value}
            title={`${label} (Ctrl+${at + 1})`}
            onClick={() => props.onChangeScreen(value)}
          >
            <Icon size={21} strokeWidth={1.8} />
            {label}
          </button>
        ))}
      </div>
      <span className="grow" />
      <button
        type="button"
        className="rail-item"
        aria-current={props.skillsOpen ? "page" : undefined}
        onClick={props.onOpenSkills}
      >
        <BookOpen size={19} strokeWidth={1.8} />
        Skills
      </button>
      <button type="button" className="rail-item" onClick={props.onOpenSettings}>
        <Settings size={19} strokeWidth={1.8} />
        Settings
      </button>
      <button
        type="button"
        className="rail-item icon"
        aria-label={`Switch to ${other} theme`}
        title={`Switch to ${other} theme`}
        onClick={props.onToggleTheme}
      >
        {props.theme === "light" ? <Moon size={18} strokeWidth={1.8} /> : <Sun size={18} strokeWidth={1.8} />}
      </button>
      {props.user && (
        <button
          type="button"
          className="rail-user"
          aria-label={props.user.full}
          title="Open your profile"
          onClick={props.onOpenProfile}
        >
          {props.user.initials}
        </button>
      )}
    </div>
  );
}
