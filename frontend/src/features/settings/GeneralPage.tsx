import { useState } from "react";
import { type ReadingWidth, useLiveTokenSpeed, useReadingWidth, useVisualEffects } from "../../utils/appearance";
import { Switch } from "../models/load/controls";
import { UpdateSettings } from "../updates/UpdateSettings";
import type { AppUpdates } from "../updates/useAppUpdate";
import type { PageProps } from "./draft";
import { SettingRow } from "./SettingRow";

type TextSize = "small" | "default" | "large";

const NUMBERS = [
  ["max_output_tokens", "Longest answer, in tokens", "One token is about three quarters of a word.", 256, undefined],
  ["max_steps_per_turn", "Most steps for one message", "A step reads, changes or runs something.", 10, 500],
] as const;

const CHECKS = [
  ["second_look", "Look over finished tasks again (long jobs)", "Runs a fresh diff check after passing tests; only test-proven bugs trigger a repair."],
  ["test_after_answer", "Run the project's tests after an answer that changed files", "Baselines tests before editing and re-runs once after; on by default in --benchmark-mode."],
  ["verify_after_edit", "Prompt to verify code edits with a command", "Reminds the model once to run a check when no auto-detected test suite ran."],
  ["explore_tool", "Allow read-only Explore sub-agent", "Lets Code mode search large repos in an isolated context without bloating the main chat."],
  ["code_craft_review", "Run a one-pass code craft review on larger edits", "Optional self-review after editing 2+ files or 40+ lines."],
] as const;

export function GeneralPage({ draft, set, updates }: PageProps & { updates: AppUpdates }) {
  const [textSize, setTextSize] = useState<TextSize>(() => {
    const saved = window.localStorage.getItem("harnass_text_size");
    return saved === "small" || saved === "large" ? saved : "default";
  });
  const [highContrast, setHighContrast] = useState(
    () => window.localStorage.getItem("harnass_contrast") === "high",
  );
  const [readingWidth, setReadingWidth] = useReadingWidth();
  const [visualEffects, setVisualEffects] = useVisualEffects();
  const [liveTokenSpeed, setLiveTokenSpeed] = useLiveTokenSpeed();

  const changeSize = (next: TextSize) => {
    setTextSize(next);
    window.localStorage.setItem("harnass_text_size", next);
    document.documentElement.setAttribute("data-size", next);
  };
  const toggleContrast = (on: boolean) => {
    setHighContrast(on);
    if (on) {
      window.localStorage.setItem("harnass_contrast", "high");
      document.documentElement.setAttribute("data-contrast", "high");
    } else {
      window.localStorage.removeItem("harnass_contrast");
      document.documentElement.removeAttribute("data-contrast");
    }
  };

  return (
    <>
      <SettingRow name="Text size" hint="Changes the reading size across the app.">
        {(id, hintId) => (
          <select
            id={id}
            aria-describedby={hintId}
            className="input-line ui-select"
            value={textSize}
            onChange={(e) => changeSize(e.target.value as TextSize)}
          >
            <option value="small">Small</option>
            <option value="default">Default</option>
            <option value="large">Large</option>
          </select>
        )}
      </SettingRow>
      <SettingRow name="High contrast" hint="Stronger text and border contrast (WCAG AAA).">
        <Switch label="High contrast" on={highContrast} onChange={toggleContrast} />
      </SettingRow>
      <SettingRow name="Reading width" hint="Wider layout helps with code blocks, tables, and split diffs.">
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
      <SettingRow
        name="Visual effects"
        hint="Frosted blur, gentle animations, and Welcome dashboard cards. Turn off for maximum battery and GPU savings."
      >
        <Switch label="Visual effects" on={visualEffects} onChange={setVisualEffects} />
      </SettingRow>
      <SettingRow
        name="Live token speed"
        hint="Show estimated tokens per second while generating. When off, speed and token count appear when the answer finishes."
      >
        <Switch label="Live token speed" on={liveTokenSpeed} onChange={setLiveTokenSpeed} />
      </SettingRow>
      {NUMBERS.map(([key, name, hint, min, max]) => (
        <SettingRow key={key} name={name} hint={hint}>
          {(id, hintId) => (
            <input
              id={id}
              aria-describedby={hintId}
              type="number"
              className="input-line number"
              min={min}
              max={max}
              step={max ? 10 : 256}
              value={draft[key]}
              onChange={(e) => set({ [key]: Number(e.target.value) })}
            />
          )}
        </SettingRow>
      ))}
      <div className="settings-group-title">Code verification &amp; accuracy</div>
      {CHECKS.map(([key, name, hint]) => (
        <SettingRow key={key} name={name} hint={hint}>
          <Switch label={name} on={draft[key]} onChange={(on) => set({ [key]: on })} />
        </SettingRow>
      ))}
      <UpdateSettings
        updates={updates}
        daily={draft.check_app_updates}
        onDaily={(on) => set({ check_app_updates: on })}
      />
    </>
  );
}
