import type { CloudSpending, LoadedModelInfo, RolloverMode } from "../../api/client";
import { Select } from "../../components/Select";
import type { Harness } from "../../state/useHarness";
import { costWords } from "../../utils/cloudKeys";
import { chatLimit, contextOf, findMatchingModel, shortenTo } from "../../utils/models";
import { doubling, SliderSetting } from "../models/load/controls";
import type { Draft, PageProps } from "./draft";
import { ReadChatsSettings } from "./ReadChatsSettings";
import { SettingRow } from "./SettingRow";

/** What the app starts with, and how far the sliders go: some models at online services hold a million tokens */
const LONG_CHAT = { soft_token_cap: 10_000, rollover_floor_tokens: 2_800 };
const MOST = 1_000_000;
/** Whole numbers that are easy to read, such as 45,000 and 350,000 */
const roundTo = (tokens: number) => (tokens < 20_000 ? 500 : tokens < 100_000 ? 1_000 : 10_000);

/** What it costs when the model reads a chat of this size. Every message sends the whole chat again. */
function ReadingCost({ model, tokens }: { model: LoadedModelInfo | null; tokens: number }) {
  const price = model?.price;
  if (!model?.service || (price && price.read === 0)) return null;
  if (!price) return <p className="hint">With an online service, every message sends the whole chat again. A longer chat costs more.</p>;
  const cost = (rupees: number) => costWords({ costs: { [price.currency]: (tokens * rupees) / 1e6 } } as CloudSpending);
  return (
    <p className="hint">
      Every message sends the whole chat again. With {model.display_name || model.model_id}, reading{" "}
      {tokens.toLocaleString("en-US")} tokens costs up to {cost(price.read)}
      {price.cached != null && price.cached < price.read && `, and ${cost(price.cached)} while the service still remembers them`}.
    </p>
  );
}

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
  const model = findMatchingModel(h.models, h.activeModelId);
  const context = contextOf(model);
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
        hint="Both options run on your computer, without calling the model."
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
          scale={doubling(2_000, MOST, roundTo)}
          unit=" tokens"
          grouped
          text="A small number answers sooner, a large one remembers more."
          row={{
            setting: "soft_token_cap",
            changed: draft.soft_token_cap !== LONG_CHAT.soft_token_cap,
            onReset: () => set(LONG_CHAT),
          }}
          onChange={(size) => {
            if (size === null) return;
            // The standard fits every size by itself. What somebody chose has to stay clearly shorter than what is long
            const left = draft.rollover_floor_tokens;
            const fits = left === LONG_CHAT.rollover_floor_tokens ? left : Math.min(left, Math.floor(size / 2));
            set({ soft_token_cap: size, rollover_floor_tokens: fits });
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
          scale={doubling(500, Math.max(half, floor), (tokens) => (tokens < 10_000 ? 100 : roundTo(tokens)))}
          unit=" tokens"
          grouped
          text="What you wrote stays word for word, as far as there is room."
          row={{
            setting: "rollover_floor_tokens",
            changed: draft.rollover_floor_tokens !== LONG_CHAT.rollover_floor_tokens,
            onReset: () => set({ rollover_floor_tokens: LONG_CHAT.rollover_floor_tokens }),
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
      <ReadingCost model={model} tokens={longFrom} />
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
