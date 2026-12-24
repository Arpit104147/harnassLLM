import { Switch } from "../models/load/controls";
import { UpdateSettings } from "../updates/UpdateSettings";
import type { AppUpdates } from "../updates/useAppUpdate";
import type { PageProps } from "./draft";
import { SettingRow } from "./SettingRow";

const NUMBERS = [
  ["max_output_tokens", "Longest answer, in tokens", "One token is about three quarters of a word.", 256, undefined],
  ["max_steps_per_turn", "Most steps for one message", "A step reads, changes or runs something.", 10, 500],
] as const;

const CHECKS = [
  ["second_look", "Look over finished tasks again (long jobs)"],
  ["test_after_answer", "Run the project's tests after an answer that changed files"],
] as const;

export function GeneralPage({ draft, set, updates }: PageProps & { updates: AppUpdates }) {
  return (
    <>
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
      {CHECKS.map(([key, name]) => (
        <SettingRow key={key} name={name}>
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
