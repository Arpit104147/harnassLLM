import type { RolloverMode } from "../../api/client";
import { Select } from "../../components/Select";
import type { Harness } from "../../state/useHarness";
import { chatLimit, contextOf, findMatchingModel, shortenTo } from "../../utils/models";
import { doubling, SliderSetting } from "../models/load/controls";
import type { Draft, PageProps } from "./draft";
import { ReadChatsSettings } from "./ReadChatsSettings";
import { SettingRow } from "./SettingRow";

/** What the app starts with, and how far the sliders go. A larger number can still be typed */
const LONG_CHAT = { soft_token_cap: 10_000, rollover_floor_tokens: 2_800 };
const SLIDER_END = 100_000;
const MOST = 1_000_000;

export function LengthPage({
  draft,
  set,
  h,
  saved,
  onEnginePage,
  onModelContext,
}: PageProps & {
  h: Harness;
  saved: Draft;
  onEnginePage: () => void;
  /** Opens the window that sets how much the model can hold. Missing when another program runs the model */
  onModelContext?: () => void;
}) {
  const half = Math.floor(draft.soft_token_cap / 2);
  const context = contextOf(findMatchingModel(h.models, h.activeModelId));
  const longFrom = chatLimit(draft.soft_token_cap, context);
  const floor = shortenTo(draft.soft_token_cap, draft.rollover_floor_tokens);
  return (
    <>
      <SettingRow name="When a chat gets long" hint="Archived messages stay searchable.">
        <Select<RolloverMode>
          label="When a chat gets long"
          value={draft.rollover_mode}
          options={[
            ["auto", "Archive older messages by itself"],
            ["ask", "Remind me first"],
            ["off", "Do nothing"],
          ]}
          onChange={(rollover_mode) => set({ rollover_mode })}
        />
      </SettingRow>
      <SettingRow
        name="Automatic shortening style"
        hint="Both options run locally in milliseconds without calling the model."
      >
        <Select<"archive" | "fast_compress">
          label="Automatic shortening style"
          value={draft.auto_rollover_strategy}
          options={[
            ["archive", "Archive only (0 LLM)"],
            ["fast_compress", "Fast compress summary + archive (0 LLM)"],
          ]}
          onChange={(auto_rollover_strategy) => set({ auto_rollover_strategy })}
        />
      </SettingRow>
      <div className="load-rows narrow">
        <SliderSetting
          label="Long means more than, in tokens"
          value={draft.soft_token_cap}
          knob={draft.soft_token_cap}
          min={2_000}
          max={MOST}
          scale={doubling(2_000, Math.max(SLIDER_END, draft.soft_token_cap), 500)}
          unit=" tokens"
          text="A small number answers sooner, a large one remembers more."
          row={{
            setting: "soft_token_cap",
            changed: draft.soft_token_cap !== LONG_CHAT.soft_token_cap,
            onReset: () => set(LONG_CHAT),
          }}
          onChange={(size) => {
            if (size === null) return;
            // What is left has to be clearly shorter than what is long
            set({ soft_token_cap: size, rollover_floor_tokens: Math.min(draft.rollover_floor_tokens, Math.floor(size / 2)) });
          }}
        />
      </div>
      <div className="load-rows narrow">
        <SliderSetting
          label="Shorten it to about, in tokens"
          value={floor}
          knob={floor}
          min={500}
          max={Math.max(half, floor)}
          scale={doubling(500, Math.max(half, floor), 100)}
          unit=" tokens"
          text="What you wrote stays word for word, as far as there is room."
          row={{
            setting: "rollover_floor_tokens",
            changed: draft.rollover_floor_tokens !== LONG_CHAT.rollover_floor_tokens,
            onReset: () => set({ rollover_floor_tokens: Math.min(LONG_CHAT.rollover_floor_tokens, half) }),
          }}
          onChange={(size) => size !== null && set({ rollover_floor_tokens: size })}
        />
      </div>
      {longFrom < draft.soft_token_cap && (
        <p className="hint">
          Your model has a context of {context.toLocaleString("en-US")} tokens. Its chats are shortened at{" "}
          {longFrom.toLocaleString("en-US")}, so that there is room for the answer.{" "}
          {onModelContext && (
            <button type="button" className="text-link" onClick={onModelContext}>
              Change what the model can hold
            </button>
          )}
        </p>
      )}
      <ReadChatsSettings
        client={h.client}
        on={draft.keep_read_chats}
        gb={draft.keep_read_chats_gb}
        saved={`${saved.keep_read_chats} ${saved.keep_read_chats_gb}`}
        onChange={set}
        onEnginePage={onEnginePage}
      />
    </>
  );
}
