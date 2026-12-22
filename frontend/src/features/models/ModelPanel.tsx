import { useState } from "react";
import { ArrowRight, MessageCircle, X } from "lucide-react";
import type { EngineOverview, EngineStatus, LibraryItem, ModelSettings } from "../../api/client";
import { effortName } from "../../utils/describe";
import { Abilities, formatBytes, MemoryBar, SettingRow } from "./parts";
import { SettingControl } from "./SettingControl";
import { SETTING_GROUPS, countSettings } from "./settingsTable";
import { TuningCard } from "./TuningCard";
import type { ModelDraft } from "./useModels";

type Tab = "info" | "load" | "answers";
const TABS: [Tab, string][] = [
  ["info", "Info"],
  ["load", "Load"],
  ["answers", "Answers"],
];
/** The settings people change most. The rest is one click away */
const FIRST = ["context_length", "gpu_layers", "speculation", "unload_after_minutes"];
const FIRST_SETTINGS = SETTING_GROUPS.flatMap((g) => g.settings)
  .filter((s) => FIRST.includes(s.key))
  .sort((a, b) => FIRST.indexOf(a.key) - FIRST.indexOf(b.key));

type AnswerKey = keyof ModelSettings["answer"];
const ANSWER_SETTINGS: [AnswerKey, string, string, number, number][] = [
  ["temperature", "Temperature", "Low is precise, high is creative.", 5, 0.1],
  ["top_k", "Top K", "Picks from this many of the likeliest words.", 1000, 1],
  ["top_p", "Top P", "Picks from the likeliest words that together reach this share.", 1, 0.05],
  ["min_p", "Min P", "Leaves out words that are much less likely than the best one.", 1, 0.01],
  ["repeat_penalty", "Repeat penalty", "Above 1, the model repeats itself less.", 3, 0.05],
];

function Info({ model }: { model: LibraryItem }) {
  const levels = Object.keys(model.thinking.levels);
  const facts: [string, string | null][] = [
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
    ["File", model.path],
    ["Vision file", model.vision_path ?? null],
  ];
  return (
    <dl className="facts">
      {facts.map(([label, value]) =>
        value ? (
          <div key={label} className="fact">
            <dt>{label}</dt>
            <dd className={label.toLowerCase().includes("file") ? "path" : undefined}>{value}</dd>
          </div>
        ) : null,
      )}
    </dl>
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
              draft.change({ ...settings, answer: { ...answer, [key]: value } });
            }}
          />
        </SettingRow>
      ))}
    </>
  );
}

/** Facts, settings and the load button for one model. */
export function ModelPanel({
  model,
  draft,
  status,
  tuning,
  engines,
  onAllSettings,
  onTune,
  onStopTuning,
  onLoad,
  onUnload,
  onUse,
  onClose,
}: {
  model: LibraryItem;
  draft: ModelDraft | null;
  status: EngineStatus | null;
  tuning: EngineOverview["tuning"] | null;
  engines: [string, string][];
  onAllSettings: () => void;
  onTune: () => void;
  onStopTuning: () => void;
  onLoad: () => void;
  onUnload: () => void;
  onUse: () => void;
  onClose: () => void;
}) {
  const [tab, setTab] = useState<Tab>("load");
  const chat = model.kind === "chat" && !model.problem;
  const mine = status?.model_id === model.id;
  const loaded = mine && (status.state === "ready" || status.state === "sleeping");
  const loading = mine && status.state === "loading";
  const percent = Math.round((status?.progress ?? 0) * 100);
  const tooBig = draft?.memory?.fits === false;

  return (
    <aside className="model-panel" aria-label={model.name}>
      <header>
        <div>
          <h2>{model.name}</h2>
          <p className="muted">
            {[model.quantization, model.layers && `${model.layers} layers`, model.experts && `${model.experts} experts`]
              .filter(Boolean)
              .join(" · ")}
            <Abilities model={model} />
          </p>
        </div>
        <button type="button" className="ghost-btn" aria-label="Close" onClick={onClose}>
          <X size={15} />
        </button>
      </header>
      <div className="tabs" role="tablist" aria-label="About this model">
        {TABS.map(([id, label]) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={tab === id}
            disabled={id !== "info" && !chat}
            onClick={() => setTab(id)}
          >
            {label}
          </button>
        ))}
      </div>
      <div className="model-panel-body" role="tabpanel">
        {model.problem && <p className="error-text">{model.problem}</p>}
        {!chat && !model.problem && (
          <p className="hint">This model does not chat. It helps other programs or other models.</p>
        )}
        {(tab === "info" || !chat) && <Info model={model} />}
        {chat && tab === "answers" && draft && <Answers draft={draft} />}
        {chat && tab === "load" && draft && (
          <>
            {draft.plan.problem ? (
              <p className="error-text">{draft.plan.problem}</p>
            ) : (
              <MemoryBar memory={draft.memory} error={draft.memoryError} />
            )}
            {FIRST_SETTINGS.map((setting) => (
              <SettingControl
                key={setting.key}
                setting={setting}
                model={model}
                settings={draft.settings.load}
                standard={draft.plan.standard.load}
                engines={engines}
                onChange={(patch) =>
                  draft.change({ ...draft.settings, load: { ...draft.settings.load, ...patch } })
                }
              />
            ))}
            <button type="button" className="text-link" onClick={onAllSettings}>
              All {countSettings(model)} settings
              <ArrowRight size={14} />
            </button>
            <TuningCard tuning={tuning} modelId={model.id} onStart={onTune} onStop={onStopTuning} />
          </>
        )}
      </div>
      {chat && (
        <footer>
          {mine && status.state === "failed" && <p className="error-text">{status.error}</p>}
          {tooBig && !loading && (
            <p className="hint">Loading it anyway can make your computer very slow, or end other programs.</p>
          )}
          {draft?.changed && loaded && tab === "load" && (
            <p className="hint">Changes work after loading the model again.</p>
          )}
          <div className="field-row">
            {loading ? (
              <button type="button" className="btn wide" onClick={onUnload}>
                Loading {percent}% · Cancel
              </button>
            ) : loaded && !draft?.changed ? (
              <>
                <button type="button" className="btn" onClick={onUnload}>
                  Unload
                </button>
                <button type="button" className="btn primary wide" onClick={onUse}>
                  <MessageCircle size={15} />
                  Use in new chat
                </button>
              </>
            ) : (
              <button
                type="button"
                className={`btn wide ${tooBig ? "" : "primary"}`}
                disabled={!draft || Boolean(draft.plan.problem) || tuning?.running}
                onClick={onLoad}
              >
                {tooBig
                  ? "Load anyway"
                  : loaded
                    ? "Save and load again"
                    : draft?.changed
                      ? "Save and load"
                      : "Load model"}
              </button>
            )}
          </div>
        </footer>
      )}
    </aside>
  );
}
