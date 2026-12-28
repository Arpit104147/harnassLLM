import { Check } from "lucide-react";
import {
  LOOK_IDS,
  type Look,
  type ReadingWidth,
  type TextSize,
  type ThemeChoice,
  useHighContrast,
  useLook,
  useReadingWidth,
  useTextSize,
  useTheme,
  useThemeChoice,
  useVisualEffects,
} from "../../utils/appearance";
import { Switch } from "../models/load/controls";
import { SettingRow } from "./SettingRow";
import "./design.css";

export const LOOKS: Record<Look, [name: string, text: string]> = {
  rooms: ["Rooms", "A colour for every screen"],
  glass: ["Glass", "Panels on coloured light"],
  block: ["Block", "Thick lines, strong colours"],
  blueprint: ["Blueprint", "A drawing on grid paper"],
  paper: ["Paper", "Warm and quiet"],
  journal: ["Journal", "The letters of a book"],
  graphite: ["Graphite", "Black, white and orange"],
  terminal: ["Terminal", "The letters of code"],
};
const ROWS: [string, readonly Look[]][] = [
  ["Colourful", LOOK_IDS.slice(0, 4)],
  ["Calm", LOOK_IDS.slice(4)],
];
const ROOMS = ["chat", "research", "code", "models", "editor"];
const THEMES: [ThemeChoice, string][] = [
  ["light", "Light"],
  ["dark", "Dark"],
  ["system", "Like the computer"],
];
const SIZES: [TextSize, string][] = [
  ["small", "Small"],
  ["default", "Default"],
  ["large", "Large"],
];
const WIDTHS: [ReadingWidth, string][] = [
  ["standard", "Standard"],
  ["wide", "Wide"],
];

/** Buttons beside each other, of which one is chosen */
function Choice<T extends string>({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: [T, string][];
  value: T;
  onChange: (value: T) => void;
}) {
  return (
    <div className="mode-switch" role="radiogroup" aria-label={label}>
      {options.map(([id, name]) => (
        <button key={id} type="button" role="radio" aria-checked={value === id} onClick={() => onChange(id)}>
          {name}
        </button>
      ))}
    </div>
  );
}

/** A small drawing of the app. It uses the real colours, because the design is set on it as on the whole page. */
function Preview({ look, theme }: { look: Look; theme: "light" | "dark" }) {
  return (
    <span className="look-preview" data-look={look} data-theme={theme} data-room="chat" aria-hidden="true">
      <span className="pv-rail">
        <i className="pv-core" />
        {ROOMS.map((room) => (
          <i key={room} className="pv-dot" />
        ))}
      </span>
      <span className="pv-list">
        <i className="pv-new" />
        <i />
        <i />
        <i />
      </span>
      <span className="pv-main">
        <b className="pv-letters">Aa</b>
        <span className="pv-box">
          <i className="pv-line" />
          <i className="pv-send" />
        </span>
      </span>
      {look === "rooms" && (
        <span className="pv-rooms">
          {ROOMS.map((room) => (
            <i key={room} data-look="rooms" data-theme={theme} data-room={room} />
          ))}
        </span>
      )}
    </span>
  );
}

/** How the app looks. Every choice counts at once. */
export function DesignPage() {
  const [look, setLook] = useLook();
  const theme = useTheme();
  const [choice, setChoice] = useThemeChoice();
  const [textSize, setTextSize] = useTextSize();
  const [highContrast, setHighContrast] = useHighContrast();
  const [readingWidth, setReadingWidth] = useReadingWidth();
  const [visualEffects, setVisualEffects] = useVisualEffects();
  return (
    <>
      {/* First, because it changes all the drawings below */}
      <SettingRow name="Light or dark">
        <Choice label="Light or dark" options={THEMES} value={choice} onChange={setChoice} />
      </SettingRow>
      <fieldset className="looks">
        <legend>Design</legend>
        {ROWS.map(([row, ids]) => (
          <div key={row} className="look-row">
            <span className="look-row-name">{row}</span>
            {ids.map((id) => (
              <label key={id} className="look">
                <input
                  type="radio"
                  name="look"
                  aria-label={LOOKS[id][0]}
                  aria-describedby={`look-${id}`}
                  checked={look === id}
                  onChange={() => setLook(id)}
                />
                <Preview look={id} theme={theme} />
                {look === id && (
                  <span className="look-chosen" aria-hidden="true">
                    <Check size={13} strokeWidth={3} />
                  </span>
                )}
                <span className="look-name">{LOOKS[id][0]}</span>
                <small id={`look-${id}`}>{LOOKS[id][1]}</small>
              </label>
            ))}
          </div>
        ))}
      </fieldset>
      <SettingRow name="Text size">
        <Choice label="Text size" options={SIZES} value={textSize} onChange={setTextSize} />
      </SettingRow>
      <SettingRow name="Reading width" hint="Wide leaves more room for code, tables and changes side by side.">
        <Choice label="Reading width" options={WIDTHS} value={readingWidth} onChange={setReadingWidth} />
      </SettingRow>
      <SettingRow name="High contrast" hint="Stronger text and lines. It replaces the colours of the design.">
        <Switch label="High contrast" on={highContrast} onChange={setHighContrast} />
      </SettingRow>
      <SettingRow name="Animations" hint="Small movements when something opens or changes.">
        <Switch label="Animations" on={visualEffects} onChange={setVisualEffects} />
      </SettingRow>
    </>
  );
}
