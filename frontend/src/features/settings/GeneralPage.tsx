import { Choice } from "../../components/Choice";
import { useLiveTokenSpeed } from "../../utils/appearance";
import { Switch } from "../models/load/controls";
import { UpdateSettings } from "../updates/UpdateSettings";
import type { AppUpdates } from "../updates/useAppUpdate";
import type { PageProps } from "./draft";
import { SettingRow } from "./SettingRow";
import { AUTO_HINT, CHECK_LEVELS } from "./checkLevels";

const NUMBERS = [
  ["max_output_tokens", "Longest answer, in tokens", "One token is about three quarters of a word.", 256, undefined, 256],
  ["max_skills", "Most skills for one message", "In Code. The app takes only those that fit, mostly one to three, and each one is about 80 tokens. Small models work better with few.", 1, 10, 1],
] as const;

/** 0 stands for no limit */
const STEPS = [
  ["max_steps_per_turn", "Most steps for one message", "With a model on this computer. A step reads, changes or runs something. When the app finds mistakes in finished work, it counts again, up to four times.", [30, 60, 150, 0]],
  ["online_max_steps", "Most steps with an online model", "Every step costs money there, so there is always a limit.", [30, 60, 150, 500]],
] as const;

/** For one task of a long job. 0: as the level says, or no limit */
const REPAIRS = [
  ["repair_max_tries", "Most tries for a task of a long job", "0 lets the level decide: 2 for Fast, 3 as a rule, 5 for Extreme.", 10, 1],
  ["repair_max_minutes", "Most minutes to repair a task", "0 for no limit. When it is reached, the best state so far stays.", 1440, 1],
  ["repair_max_cost", "Most cost to repair a task online", "In the currency of the service. 0 for no limit.", 1000, 0.1],
] as const;

const CHECKS = [
  ["help_when_stuck", "Help a model that goes in circles", "After the third same step, the app tells the model what it did, what came back and what is wrong with that. If this is not enough, the model begins once more with the report, without its wrong attempts."],
  ["rule_check", "Compare finished work with your task", "For tasks with three or more points. The model is asked for each rule where it is done, and goes on with what is missing."],
  ["page_check", "Open a finished web page once", "In a hidden browser without internet, to find mistakes that only show there. Needs Chrome, Chromium, Edge or Brave."],
  ["browser_tool", "Let the model use a browser", "In Code. The model opens the project's pages and your dev servers in a hidden browser, clicks, types and measures. No internet, and an empty profile. Its tool costs about 200 tokens."],
  ["browser_gpu", "Draw the browser with the graphics card", "For real frame numbers when the model measures a page. Off, the processor draws, the same on every computer, and the numbers are an estimate. Each measurement says which one drew."],
  ["second_look", "Look over finished work again", "After each task of a long job, and once after a Code answer that changed code. Only a mistake that a small test proves goes back to the model. You see the other doubts."],
  ["test_after_answer", "Run the project's tests after an answer that changed files", "Baselines tests before editing and re-runs once after; on by default in --benchmark-mode."],
  ["verify_after_edit", "Prompt to verify code edits with a command", "Reminds the model once to run a check when no auto-detected test suite ran."],
  ["explore_tool", "Let the model explore the project", "In Code. A search of the project that keeps the main chat short. It asks no extra model, except for an online model with Multi-Agent Mode on."],
  ["lsp_enabled", "Use language servers that are installed", "Such as pyright or gopls, for exact names, types and mistakes. The app downloads none, and without one everything works as before."],
  ["retrieval_context", "Point the model to code that fits a question", "In Code. A few places in the project, about 60 tokens, found with no model call."],
  ["adaptive_reasoning", "Choose how long the model thinks", "Off: a chat without a chosen effort uses the model's usual one. On: the app chooses it for each message, as with Auto. An effort that you chose stays as it is."],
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
      {STEPS.map(([key, name, hint, usual]) => {
        const now = draft[key];
        const numbers: number[] = (usual as readonly number[]).includes(now) ? [...usual] : [now, ...usual];
        numbers.sort((a, b) => (a || Infinity) - (b || Infinity));
        return (
          <SettingRow key={key} name={name} hint={hint}>
            <Choice
              label={name}
              options={numbers.map((n) => [String(n), n ? String(n) : "No limit"])}
              value={String(now)}
              onChange={(n) => set({ [key]: Number(n) })}
            />
          </SettingRow>
        );
      })}
      <div className="settings-group-title">Code verification &amp; accuracy</div>
      <SettingRow
        name="How carefully finished work is checked"
        hint={
          draft.verification_level === "auto"
            ? AUTO_HINT
            : CHECK_LEVELS.find((l) => l.id === draft.verification_level)?.hint
        }
      >
        <Choice
          label="How carefully finished work is checked"
          options={[["auto", "Auto"], ...CHECK_LEVELS.map((l): [typeof l.id, string] => [l.id, l.label])]}
          value={draft.verification_level}
          onChange={(level) => set({ verification_level: level })}
        />
      </SettingRow>
      {REPAIRS.map(([key, name, hint, max, step]) => (
        <SettingRow key={key} name={name} hint={hint}>
          {(id, hintId) => (
            <input
              id={id}
              aria-describedby={hintId}
              type="number"
              className="input-line number"
              min={0}
              max={max}
              step={step}
              value={draft[key]}
              onChange={(e) => set({ [key]: Math.max(0, Number(e.target.value)) })}
            />
          )}
        </SettingRow>
      ))}
      <SettingRow
        name="Exact tool calls"
        hint="Auto asks LM Studio and the built-in engine to keep calls of the app's own tools to their form. With other programs and online models it changes nothing. It can make a small model slower."
      >
        <Choice
          label="Exact tool calls"
          options={[["off", "Off"], ["auto", "Auto"]]}
          value={draft.constrained_tool_calls}
          onChange={(value) => set({ constrained_tool_calls: value })}
        />
      </SettingRow>
      <SettingRow
        name="Test the tests with small mistakes"
        hint="Mutation testing: the app puts small mistakes into a copy of the project and checks that the tests notice. It leaves code alone that works with files, programs, databases or the network. The tests really run, so keep it off where they use real data. It is slow, up to 5 minutes, so it comes last. With a button in Changes you can also start it yourself."
      >
        <Choice
          label="Test the tests with small mistakes"
          options={[["off", "Off"], ["deep", "From Deep checks"], ["extreme", "Only with Extreme"]]}
          value={draft.mutation_testing}
          onChange={(value) => set({ mutation_testing: value })}
        />
      </SettingRow>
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
