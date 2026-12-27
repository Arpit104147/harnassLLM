import { Check } from "lucide-react";
import {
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

export const LOOKS: [Look, string, string][] = [
  ["rooms", "Rooms", "Every screen has a colour of its own"],
  ["graphite", "Graphite", "Black and white, with orange signs"],
  ["glass", "Glass", "Floating panels on coloured light"],
  ["paper", "Paper", "Warm and quiet, as the app was before"],
];
const ROOMS = ["chat", "research", "code", "models", "editor"];
const THEMES: [ThemeChoice, string][] = [
  ["light", "Light"],
  ["dark", "Dark"],
  ["system", "Like the computer"],
];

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
      <fieldset className="looks">
        <legend>Design</legend>
        {LOOKS.map(([id, name, text]) => (
          <label key={id} className="look">
            <input
              type="radio"
              name="look"
              aria-label={name}
              checked={look === id}
              onChange={() => setLook(id)}
            />
            <Preview look={id} theme={theme} />
            <span className="look-name">
              {name}
              {look === id && <Check size={15} aria-hidden="true" />}
            </span>
            <small>{text}</small>
          </label>
        ))}
      </fieldset>
      <SettingRow name="Light or dark">
        <div className="mode-switch" role="radiogroup" aria-label="Light or dark">
          {THEMES.map(([id, label]) => (
            <button key={id} type="button" role="radio" aria-checked={choice === id} onClick={() => setChoice(id)}>
              {label}
            </button>
          ))}
        </div>
      </SettingRow>
      <SettingRow name="Text size">
        {(id, hintId) => (
          <select
            id={id}
            aria-describedby={hintId}
            className="input-line ui-select"
            value={textSize}
            onChange={(e) => setTextSize(e.target.value as TextSize)}
          >
            <option value="small">Small</option>
            <option value="default">Default</option>
            <option value="large">Large</option>
          </select>
        )}
      </SettingRow>
      <SettingRow name="Reading width" hint="Wide leaves more room for code, tables and changes side by side.">
        {(id, hintId) => (
          <select
            id={id}
            aria-describedby={hintId}
            className="input-line ui-select"
            value={readingWidth}
            onChange={(e) => setReadingWidth(e.target.value as ReadingWidth)}
          >
            <option value="standard">Standard</option>
            <option value="wide">Wide</option>
          </select>
        )}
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
