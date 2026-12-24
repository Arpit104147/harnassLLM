import { Switch } from "../models/load/controls";
import type { PageProps } from "./draft";
import { SettingRow } from "./SettingRow";

const LINES = [
  ["profile_name", "Full name", 100, ""],
  ["profile_call", "What should the model call you?", 50, ""],
  ["profile_work", "What do you do?", 200, "For example: student"],
] as const;

export function ProfilePage({ draft, set, tokens }: PageProps & { tokens: number }) {
  return (
    <>
      {LINES.map(([key, name, maxLength, placeholder]) => (
        <SettingRow key={key} name={name}>
          {(id) => (
            <input
              id={id}
              type="text"
              className="input-line"
              maxLength={maxLength}
              autoComplete="off"
              placeholder={placeholder}
              value={draft[key]}
              onChange={(e) => set({ [key]: e.target.value })}
            />
          )}
        </SettingRow>
      ))}
      <SettingRow
        wide
        name="How do you like your answers, and what should the model know about you?"
      >
        {(id) => (
          <>
            <textarea
              id={id}
              className="input-line"
              rows={5}
              maxLength={2000}
              placeholder="For example: Answer in simple English. I study computer science."
              value={draft.chat_instructions}
              onChange={(e) => set({ chat_instructions: e.target.value })}
            />
            <small className="hint">{draft.chat_instructions.length} of 2,000 characters</small>
          </>
        )}
      </SettingRow>
      <SettingRow name="Also in Code mode">
        <Switch label="Also in Code mode" on={draft.profile_in_code} onChange={(on) => set({ profile_in_code: on })} />
      </SettingRow>
      <p className="hint">
        {tokens ? `Your saved profile adds about ${tokens} tokens to every new chat.` : "An empty profile adds no tokens."}{" "}
        It is only sent to the model server you chose. Changes count from your next new chat.
      </p>
    </>
  );
}
