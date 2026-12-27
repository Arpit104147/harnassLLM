import { useLiveTokenSpeed } from "../../utils/appearance";
import { Switch } from "../models/load/controls";
import { UpdateSettings } from "../updates/UpdateSettings";
import type { AppUpdates } from "../updates/useAppUpdate";
import type { PageProps } from "./draft";
import { SettingRow } from "./SettingRow";

const NUMBERS = [
  ["max_output_tokens", "Longest answer, in tokens", "One token is about three quarters of a word.", 256, undefined, 256],
  ["max_steps_per_turn", "Most steps for one message", "A step reads, changes or runs something. When the app finds mistakes in finished work, it counts again, up to four times.", 10, 500, 10],
  ["max_skills", "Most skills for one message", "In Code. The app takes only those that fit, mostly one to three, and each one is about 80 tokens. Small models work better with few.", 1, 10, 1],
] as const;

const CHECKS = [
  ["rule_check", "Compare finished work with your task", "For tasks with three or more points. The model is asked for each rule where it is done, and goes on with what is missing."],
  ["page_check", "Open a finished web page once", "In a hidden browser without internet, to find mistakes that only show there. Needs Chrome, Chromium, Edge or Brave."],
  ["second_look", "Look over finished tasks again (long jobs)", "Runs a fresh diff check after passing tests; only test-proven bugs trigger a repair."],
  ["test_after_answer", "Run the project's tests after an answer that changed files", "Baselines tests before editing and re-runs once after; on by default in --benchmark-mode."],
  ["verify_after_edit", "Prompt to verify code edits with a command", "Reminds the model once to run a check when no auto-detected test suite ran."],
  ["explore_tool", "Allow read-only Explore sub-agent", "Lets Code mode search large repos in an isolated context without bloating the main chat."],
  ["code_craft_review", "Run a one-pass code craft review on larger edits", "Optional self-review after editing 2+ files or 40+ lines."],
] as const;

export function GeneralPage({ draft, set, updates }: PageProps & { updates: AppUpdates }) {
  const [liveTokenSpeed, setLiveTokenSpeed] = useLiveTokenSpeed();

  return (
    <>
      <SettingRow
        name="Live token speed"
        hint="Show estimated tokens per second while generating. When off, speed and token count appear when the answer finishes."
      >
        <Switch label="Live token speed" on={liveTokenSpeed} onChange={setLiveTokenSpeed} />
      </SettingRow>
      {NUMBERS.map(([key, name, hint, min, max, step]) => (
        <SettingRow key={key} name={name} hint={hint}>
          {(id, hintId) => (
            <input
              id={id}
              aria-describedby={hintId}
              type="number"
              className="input-line number"
              min={min}
              max={max}
              step={step}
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
