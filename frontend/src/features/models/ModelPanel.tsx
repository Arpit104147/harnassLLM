import { useState } from "react";
import { Box, ChevronRight, Info as InfoIcon, MessageCircle, SlidersHorizontal, Upload } from "lucide-react";
import type { EngineOverview, EngineStatus, HarnassClient, LibraryItem, ModelSettings } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import type { Option } from "../../components/Select";
import { effortName } from "../../utils/describe";
import { Switch } from "./load/controls";
import { LoadRows } from "./load/LoadRows";
import { TemplateEditor } from "./load/TemplateEditor";
import { useStored } from "./load/useStored";
import { Abilities, formatBytes, MemoryBar, SettingRow } from "./parts";
import { TuningCard } from "./TuningCard";
import type { ModelDraft } from "./useModels";

export type PanelTab = "info" | "load" | "answers";
const TABS: [PanelTab, string, typeof InfoIcon][] = [
  ["info", "Info", InfoIcon],
  ["load", "Load", Upload],
  ["answers", "Answers", SlidersHorizontal],
];
type AnswerKey = keyof ModelSettings["answer"];
const ANSWER_SETTINGS: [AnswerKey, string, string, number, number][] = [
  ["temperature", "Temperature", "Low is precise, high is creative.", 5, 0.1],
  ["top_k", "Top K", "Picks from this many of the likeliest words.", 1000, 1],
  ["top_p", "Top P", "Picks from the likeliest words that together reach this share.", 1, 0.05],
  ["min_p", "Min P", "Leaves out words that are much less likely than the best one.", 1, 0.01],
  ["repeat_penalty", "Repeat penalty", "Above 1, the model repeats itself less.", 3, 0.05],
];

function Facts({ facts }: { facts: [string, string | null][] }) {
  return (
    <dl className="info-card">
      {facts.map(([label, value]) =>
        value ? (
          <div key={label}>
            <dt>{label}</dt>
            <dd title={value}>{value}</dd>
          </div>
        ) : null,
      )}
    </dl>
  );
}

function Info({ model }: { model: LibraryItem }) {
  const levels = Object.keys(model.thinking.levels);
  return (
    <>
      <Facts
        facts={[
          ["Name", model.id],
          ["Publisher", model.publisher || null],
          ["Architecture", model.architecture],
          ["Parameters", model.parameters || null],
          ["Compression", model.quantization || null],
          ["Longest context", model.context_length ? `${model.context_length.toLocaleString()} tokens` : null],
          ["Layers", model.layers ? String(model.layers) : null],
          ["Experts", model.experts ? `${model.experts}, ${model.experts_used} used for each word` : null],
          ["Thinking", levels.length ? levels.map(effortName).join(", ") : "No levels to choose"],
          ["Guesses ahead by itself", model.mtp ? "Yes, with MTP" : null],
          ["Size", formatBytes(model.size_bytes)],
        ]}
      />
      <details className="info-source">
        <summary>
          <ChevronRight size={14} aria-hidden="true" />
          Source file
        </summary>
        <dl className="facts">
          {[
            ["File", model.path],
            ["Vision file", model.vision_path],
          ].map(([label, value]) =>
            value ? (
              <div key={label} className="fact">
                <dt>{label}</dt>
                <dd className="path">{value}</dd>
              </div>
            ) : null,
          )}
        </dl>
      </details>
    </>
  );
}

function Answers({ draft }: { draft: ModelDraft }) {
  const { model, settings } = draft;
  const { answer } = settings;
  return (
    <>
      <p className="hint">
        Empty fields leave the choice to the model
        {Object.values(model.suggested).some((v) => v != null)
          ? ". The grey numbers are what its maker recommends."
          : "."}
      </p>
      {ANSWER_SETTINGS.map(([key, label, hint, max, step]) => (
        <SettingRow key={key} label={label} hint={hint} changed={answer[key] != null}>
          <input
            type="number"
            className="input-line"
            min={0}
            max={max}
            step={step}
            placeholder={String(model.suggested[key] ?? "Auto")}
            value={answer[key] ?? ""}
            onChange={(e) => {
              const value = e.target.value === "" ? null : Math.min(max, Math.max(0, Number(e.target.value)));
              draft.answer({ [key]: value });
            }}
          />
        </SettingRow>
      ))}
    </>
  );
}

/** The side panel of one model: what it is, and what the app remembers for it. */
export function ModelPanel({
  client,
  model,
  draft,
  error,
  status,
  tuning,
  tab,
  engines,
  helpers,
  onTab,
  onTune,
  onStopTuning,
  onLoad,
  onUnload,
  onUse,
}: {
  client: HarnassClient | null;
  model: LibraryItem;
  draft: ModelDraft | null;
  /** Why the settings could not be read or saved */
  error: string | null;
  status: EngineStatus | null;
  tuning: EngineOverview["tuning"] | null;
  tab: PanelTab;
  engines: Option<string>[];
  helpers: Option<string>[];
  onTab: (tab: PanelTab) => void;
  onTune: () => void;
  onStopTuning: () => void;
  /** Opens the window to load it */
  onLoad: () => void;
  onUnload: () => void;
  onUse: () => void;
}) {
  const [advanced, setAdvanced] = useStored("load_advanced");
  const [template, setTemplate] = useState(false);
  const chat = model.kind === "chat" && !model.problem;
  const mine = status?.model_id === model.id;
  const loaded = mine && (status.state === "ready" || status.state === "sleeping");
  const loading = mine && status.state === "loading";
  const percent = Math.round((status?.progress ?? 0) * 100);
  const shown = chat ? tab : "info";
  const load = draft?.settings.load;
  const differs = draft && JSON.stringify(load) !== JSON.stringify(draft.plan.standard.load);

  return (
    <aside className="model-panel" aria-label={model.name}>
      <header>
        <h2 title={model.name}>
          <Box size={16} aria-hidden="true" />
          <span>{model.name}</span>
        </h2>
        <p className="muted">
          {[model.quantization, model.layers && `${model.layers} layers`, model.experts && `${model.experts} experts`]
            .filter(Boolean)
            .join(" · ")}
          <Abilities model={model} />
        </p>
        {chat && (
          <div className="panel-actions">
            <button type="button" className="btn" onClick={onUse}>
              <MessageCircle size={14} />
              Use in new chat
            </button>
            {loading ? (
              <button type="button" className="btn" onClick={onUnload}>
                Loading {percent}% · Cancel
              </button>
            ) : loaded ? (
              <button type="button" className="btn" onClick={onUnload}>
                Unload
              </button>
            ) : (
              <button type="button" className="btn" disabled={tuning?.running} onClick={onLoad}>
                <Upload size={14} />
                Load model
              </button>
            )}
          </div>
        )}
        {mine && status.state === "failed" && <p className="error-text">{status.error}</p>}
      </header>
      <div className="panel-tabs" role="tablist" aria-label="About this model">
        {TABS.map(([id, label, Icon]) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={shown === id}
            disabled={id !== "info" && !chat}
            onClick={() => onTab(id)}
          >
            <Icon size={14} aria-hidden="true" />
            {label}
          </button>
        ))}
      </div>
      <div className="model-panel-body" role="tabpanel">
        {model.problem && <p className="error-text">{model.problem}</p>}
        {!chat && !model.problem && (
          <p className="hint">This model does not chat. It helps other programs or other models.</p>
        )}
        {shown === "info" && <Info model={model} />}
        {shown !== "info" && error && <p className="error-text">{error}</p>}
        {shown === "answers" && draft && <Answers draft={draft} />}
        {shown === "load" && draft && client && (
          <>
            {draft.plan.problem ? (
              <p className="error-text">{draft.plan.problem}</p>
            ) : (
              <MemoryBar
                memory={draft.memory}
                error={draft.memoryError}
                mapped={load?.load_mode === "mmap"}
              />
            )}
            <p className="hint">
              Saved for this model as you change them.
              {loaded && (
                <>
                  {draft.plan.in_use && JSON.stringify(draft.plan.in_use) !== JSON.stringify(load)
                    ? " The model runs with other ones until it is loaded again. "
                    : " Loaded with these settings. "}
                  <button type="button" className="text-link" disabled={tuning?.running} onClick={onLoad}>
                    Load again
                  </button>
                </>
              )}
            </p>
            <div className="load-rows narrow">
              <LoadRows
                model={model}
                load={draft.settings.load}
                standard={draft.plan.standard.load}
                plan={draft.plan}
                advanced={advanced}
                engines={engines}
                helpers={helpers}
                onChange={draft.change}
                onTemplate={() => setTemplate(true)}
                onReadArguments={(text) => client.readArguments(model.id, text)}
              />
            </div>
            <div className="field-row">
              <Switch label="Show advanced settings" on={advanced} onChange={setAdvanced} />
              <span>Show advanced settings</span>
              <span className="grow" />
              {differs && (
                <button type="button" className="text-link" onClick={() => draft.change(draft.plan.standard.load)}>
                  Back to standard
                </button>
              )}
            </div>
            <TuningCard tuning={tuning} modelId={model.id} onStart={onTune} onStop={onStopTuning} />
          </>
        )}
      </div>
      {template && draft && client && (
        <Dialog title="Chat template" size="large" onClose={() => setTemplate(false)}>
          <TemplateEditor
            own={draft.settings.load.chat_template}
            onRead={() => client.chatTemplate(model.id)}
            onUse={(text) => {
              draft.change({ chat_template: text });
              setTemplate(false);
            }}
          />
        </Dialog>
      )}
    </aside>
  );
}
