import { useEffect, useState } from "react";
import { Cloud, Power } from "lucide-react";
import type { EngineOverview, ProviderType } from "../../api/client";
import type { ModelState } from "../../components/BrandMark";
import type { Harness } from "../../state/useHarness";
import { costWords } from "../../utils/cloudKeys";
import { modelName } from "../../utils/describe";
import { formatContext } from "../../utils/models";

interface CardState {
  /** The model runs on the internet, at this service */
  service?: string;
  dot: "running" | "approval" | "off";
  title: string;
  text: string;
  /** Longer explanation, shown while pointing at the text */
  detail?: string;
  action?: { label: string; run: () => void; quiet?: boolean };
}

/** The built-in engine: what it does right now, with the button that fits. */
function builtIn(h: Harness, overview: EngineOverview, run: (work: Promise<unknown> | undefined) => void): CardState {
  const { status } = overview;
  const unload = { label: "Unload", quiet: true, run: () => run(h.client?.unloadEngine()) };
  const title = status.model_name || "";
  switch (status.state) {
    case "loading":
      return {
        dot: "approval",
        title,
        text: status.progress ? `Loading ${Math.round(status.progress * 100)}%` : "Loading",
        action: { ...unload, label: "Cancel" },
      };
    case "ready": {
      const bits = [
        "Loaded",
        status.context_length ? `${formatContext(status.context_length)} context` : "",
        status.engine_kind || "",
      ].filter(Boolean);
      return {
        dot: "running",
        title,
        text: bits.join(" · "),
        action: unload,
      };
    }
    case "sleeping":
      return { dot: "off", title, text: "Asleep until the next message", action: unload };
    case "failed":
      return { dot: "off", title, text: status.error ?? "", detail: status.error };
    default:
      if (h.modelsChecked && h.provider === "llamacpp" && h.models.length === 0) {
        return { dot: "off", title: "No model yet", text: "Get one under Models" };
      }
      return { dot: "off", title: h.model?.display_name ?? "No model loaded", text: "Loads with your first message" };
  }
}

/** Another program runs the models, so the app only knows what it reports. */
function external(h: Harness, onSetUp: () => void): CardState {
  const { model, activeModelId, loadingModelId } = h;
  if (h.modelsError || (!model && h.models.length === 0)) {
    return {
      dot: "off",
      title: "No model server",
      text: "Start it, or choose another",
      detail: h.modelsError ?? undefined,
      action: { label: "Set up", run: onSetUp },
    };
  }
  if (model?.service) {
    return {
      dot: "running",
      service: model.service,
      title: model.display_name ?? modelName(model.model_id),
      text: [`At ${model.service}`, model.context_length && `${formatContext(model.context_length)} context`].filter(Boolean).join(" · "),
    };
  }
  const loading = loadingModelId !== null;
  const facts = [
    model?.context_length && `${formatContext(model.context_length)} context`,
    model?.approx_ram_gb && `${model.approx_ram_gb} GB`,
  ].filter(Boolean);
  return {
    dot: loading ? "approval" : model?.is_loaded ? "running" : "off",
    title: model?.display_name ?? (modelName(activeModelId) || "Choose a model"),
    text: loading
      ? "Loading, this can take a minute"
      : model?.is_loaded
        ? facts.join(" · ") || "Loaded"
        : "Not loaded",
    action:
      model && !model.is_loaded && !loading && h.provider === "lmstudio"
        ? { label: "Load", run: () => void h.loadModel(model.model_id) }
        : undefined,
  };
}

/** What the logo and the start page say about the model that answers. */
export function modelState(h: Harness, overview: EngineOverview | null): { state: ModelState; share?: number; title: string } {
  const card = overview && h.provider === "llamacpp" ? builtIn(h, overview, () => {}) : external(h, () => {});
  const title = [card.title, card.text].filter(Boolean).join(": ");
  if (card.dot === "approval") return { state: "loading", share: overview?.status.progress ?? 0.3, title };
  if (Object.values(h.liveStatus).includes("running")) return { state: "busy", title };
  return { state: card.dot === "running" ? "ready" : "off", title };
}

/** The same in a sentence, for the start page. Empty when there is nothing to say. */
export function modelSentence(h: Harness, overview: EngineOverview | null): string {
  const { state } = modelState(h, overview);
  if (h.model?.service && state !== "busy") {
    return `${h.model.display_name ?? modelName(h.model.model_id)} answers from ${h.model.service}, on the internet.`;
  }
  const name = (h.provider === "llamacpp" && overview?.status.model_name) || h.model?.display_name || modelName(h.activeModelId);
  if (!name) return "";
  return {
    ready: `${name} is ready on this computer.`,
    busy: `${name} is busy with another answer.`,
    loading: `${name} is loading.`,
    off: `${name} loads with your first message.`,
  }[state];
}

const GB = 1e9;
const inGb = (bytes: number) => (bytes / GB).toFixed(1);

/** The memory of the computer: what the model takes, what everything else takes, and what is free. */
function MemoryBar({ system }: { system: EngineOverview["system"] }) {
  const total = system.memory_total;
  // The part that mirrors the model's file is not in `memory_used`, because the system could take it back
  const mapped = Math.min(system.engine_mapped ?? 0, system.engine_memory ?? 0);
  const used = Math.min(total, system.memory_used + mapped);
  const model = Math.min(used, system.engine_memory ?? 0);
  const rest = used - model;
  const share = used / total;
  const level = share >= 0.95 ? "critical" : share >= 0.85 ? "high" : "normal";
  const width = (bytes: number) => ({ width: `${((bytes / total) * 100).toFixed(1)}%` });
  return (
    <div
      className={`memory ${level}`}
      title={`Memory of this computer: ${inGb(total)} GB. ${
        model > 0 ? `The model takes ${inGb(model)} GB, other programs ` : "Programs take "
      }${inGb(rest)} GB, ${inGb(total - used)} GB are free.`}
    >
      <div className="memory-bar" role="presentation">
        {model > 0 && <span className="model" style={width(model)} />}
        <span className="rest" style={width(rest)} />
      </div>
      <div className="memory-words">
        {model > 0 && (
          <span>
            Model <b>{inGb(model)}</b>
          </span>
        )}
        <span>
          {model > 0 ? "Other" : "Used"} <b>{inGb(rest)}</b>
        </span>
        <span className="free">
          Free <b>{inGb(total - used)} GB</b>
        </span>
      </div>
    </div>
  );
}

const OTHER_PROGRAMS: ProviderType[] = ["lmstudio", "unsloth"];

/** Whether LM Studio or Unsloth does not answer while the app's own engine could step in. */
export function useCanStepIn(h: Harness): boolean {
  const down = Boolean(h.modelsError) && OTHER_PROGRAMS.includes(h.provider);
  const [installed, setInstalled] = useState(false);
  useEffect(() => {
    if (!down) return;
    let gone = false;
    void h.client?.listEngines().then(
      (found) => !gone && setInstalled(found.engines.some((e) => !e.problem)),
      () => {}, // without an answer there is nothing to offer
    );
    return () => {
      gone = true;
    };
  }, [down, h.client]);
  return down && installed;
}

/** The model in use and the memory of the computer, at the bottom of the list. */
export function EngineCard({
  h,
  overview,
  showBuiltIn,
  canStepIn,
  onSetUp,
  onEngineChanged,
}: {
  h: Harness;
  overview: EngineOverview | null;
  /** The Models screen is about the built-in engine, whatever the chat uses */
  showBuiltIn: boolean;
  /** See `useCanStepIn` */
  canStepIn: boolean;
  onSetUp: () => void;
  onEngineChanged: () => void;
}) {
  const run = (work: Promise<unknown> | undefined) =>
    void work?.catch((err) => h.setBanner(String(err?.message ?? err))).finally(onEngineChanged);
  const card =
    overview && (showBuiltIn || h.provider === "llamacpp") ? builtIn(h, overview, run) : external(h, onSetUp);
  const system = overview?.system;
  const currency = h.model?.price?.currency;
  const [today, month] = [costWords(h.spending?.today, currency), costWords(h.spending?.month, currency)];
  return (
    <div className="engine-card">
      <div className="engine-row">
        {card.service ? (
          <Cloud size={16} className="cloud-sign" aria-hidden="true" />
        ) : (
          <span className={`core ${card.dot}`} aria-hidden="true" />
        )}
        <div className="engine-text">
          <strong title={card.title}>{card.title}</strong>
          <span className="engine-state">
            <span className="muted" title={card.detail ?? card.text}>
              {card.text}
            </span>
            {system && system.memory_total > 0 && card.dot !== "off" && (
              <span className="engine-cpu" title="How busy the processor of this computer is">
                CPU {Math.round(system.cpu_percent)}%
              </span>
            )}
          </span>
        </div>
        {card.action &&
          (card.action.quiet && card.action.label === "Unload" ? (
            <button
              type="button"
              className="ghost-btn"
              aria-label="Unload the model"
              title="Unload the model and free its memory"
              onClick={card.action.run}
            >
              <Power size={16} />
            </button>
          ) : (
            <button type="button" className="btn small" onClick={card.action.run}>
              {card.action.label}
            </button>
          ))}
      </div>
      {card.service && today && month && (
        <div className="memory-words cost-words" title="What your services on the internet have cost, counted by the app and without tax">
          <span>
            Today <b>{today}</b>
          </span>
          <span>
            This month <b>{month}</b>
          </span>
        </div>
      )}
      {canStepIn && !showBuiltIn && (
        <div className="engine-offer">
          <button type="button" className="btn small" onClick={() => run(h.useOwnEngine())}>
            Use the app's own engine
          </button>
          <span className="muted">For this chat and new ones. Settings can change it back.</span>
        </div>
      )}
      {system && system.memory_total > 0 && <MemoryBar system={system} />}
    </div>
  );
}
