import type { CloudSpending, LoadedModelInfo, RolloverMode } from "../../api/client";
import { Select } from "../../components/Select";
import type { Harness } from "../../state/useHarness";
import { costWords } from "../../utils/cloudKeys";
import { chatLimit, contextOf, findMatchingModel, ownLimit, shortenTo } from "../../utils/models";
import { doubling, SliderSetting } from "../models/load/controls";
import type { Draft, PageProps } from "./draft";
import { ReadChatsSettings } from "./ReadChatsSettings";
import { SettingRow } from "./SettingRow";

/** What the app starts with, and how far the sliders go: some models at online services hold a million tokens */
const LONG_CHAT = { soft_token_cap: 10_000, rollover_floor_tokens: 2_800 };
const MOST = 1_000_000;
/** The limit for models at a service, as long as nobody chooses one. The backend knows for which of them it counts */
const ONLINE = 40_000;
/** Whole numbers that are easy to read, such as 45,000 and 350,000 */
const roundTo = (tokens: number) => (tokens < 20_000 ? 500 : tokens < 100_000 ? 1_000 : 10_000);

/** What counts for the online model that is chosen now, and what it costs when it reads a chat of this size. */
function OnlineModel({ model, tokens, floor, full }: { model: LoadedModelInfo | null; tokens: number; floor: number; full: boolean }) {
  if (!model?.service) return null;
  const price = model.price;
  const cost = (rate: number) => costWords({ costs: { [price?.currency ?? "USD"]: (tokens * rate) / 1e6 } } as CloudSpending);
  return (
    <p className="hint">
      A chat with {model.display_name || model.model_id} is shortened at {tokens.toLocaleString("en-US")} tokens, to about{" "}
      {floor.toLocaleString("en-US")}
      {full && `, because it can hold ${contextOf(model).toLocaleString("en-US")}`}.
      {price?.read !== 0 && " Every message sends the whole chat again, so a longer one costs more."}
      {price && price.read > 0 && ` Reading ${tokens.toLocaleString("en-US")} tokens costs up to ${cost(price.read)}`}
      {price && price.read > 0 && price.cached != null && price.cached < price.read &&
        `, and ${cost(price.cached)} while the service still remembers them`}
      {price && price.read > 0 && "."}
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
  const context = contextOf(model) || h.modelContext || 0;
  const own = ownLimit(draft, model, h.activeSession);
  const longFrom = chatLimit(own, context);
  const floor = shortenTo(draft.soft_token_cap, draft.rollover_floor_tokens);
  return (
    <>
      <SettingRow
        name="When a chat gets long"
        hint="For new chats. An open one has its own choice under Details, Context. Archived messages stay searchable."
      >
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
          text="For models on this computer. A small number answers sooner, a large one remembers more."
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
          label="With online models, in tokens"
          value={draft.online_token_cap || null}
          knob={Math.max(ONLINE, draft.soft_token_cap)}
          min={2_000}
          max={MOST}
          scale={doubling(2_000, MOST, roundTo)}
          unit=" tokens"
          grouped
          text={`Auto is ${ONLINE.toLocaleString("en-US")} where a service asks little for text that it has just read. Elsewhere it is the number above.`}
          row={{
            setting: "online_token_cap",
            changed: draft.online_token_cap !== 0,
            onReset: () => set({ online_token_cap: 0 }),
          }}
          onChange={(size) => set({ online_token_cap: size ?? 0 })}
        />
      </div>
      {context > 512 && own > context && (
        <p className="hint warn-text" role="alert">
          Your limit of {own.toLocaleString("en-US")} tokens exceeds the {context.toLocaleString("en-US")} tokens
          this model holds. The chat limit is {longFrom.toLocaleString("en-US")} to leave room for the answer.
        </p>
      )}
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
          text="What you wrote stays word for word, as far as there is room. With online models, the same share stays."
          row={{
            setting: "rollover_floor_tokens",
            changed: draft.rollover_floor_tokens !== LONG_CHAT.rollover_floor_tokens,
            onReset: () => set({ rollover_floor_tokens: LONG_CHAT.rollover_floor_tokens }),
          }}
          onChange={(size) => size !== null && set({ rollover_floor_tokens: size })}
        />
      </div>
      {longFrom < own && !model?.service && (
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
      <OnlineModel
        model={model}
        tokens={longFrom}
        floor={shortenTo(longFrom, draft.rollover_floor_tokens, draft.soft_token_cap)}
        full={longFrom < own}
      />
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
