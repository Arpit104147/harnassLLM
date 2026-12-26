import { useEffect, useState } from "react";
import { CircleStop } from "lucide-react";
import type { EngineOverview, ProviderType } from "../../api/client";
import type { Harness } from "../../state/useHarness";
import { modelName } from "../../utils/describe";
import { formatContext } from "../../utils/models";

interface CardState {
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

/** The model in use and how busy the computer is, at the bottom of the sidebar. */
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
  return (
    <>
      <div className="engine-card">
        <span className={`live-dot ${card.dot}`} />
        <div className="engine-text">
          <strong title={card.title}>{card.title}</strong>
          <span className="muted" title={card.detail}>
            {card.text}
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
              <CircleStop size={16} />
            </button>
          ) : (
            <button type="button" className="btn small" onClick={card.action.run}>
              {card.action.label}
            </button>
          ))}
        {canStepIn && !showBuiltIn && (
          <div className="engine-offer">
            <button type="button" className="btn small" onClick={() => run(h.useOwnEngine())}>
              Use the app's own engine
            </button>
            <span className="muted">For this chat and new ones. Settings can change it back.</span>
          </div>
        )}
      </div>
      {system && system.memory_total > 0 && (() => {
        const ratio = Math.min(1, Math.max(0, system.memory_used / system.memory_total));
        const pct = ratio * 100;
        const level = pct >= 95 ? "critical" : pct >= 85 ? "high" : "normal";
        const modelGb = system.engine_memory ? (system.engine_memory / 1e9).toFixed(1) : "";
        return (
          <div
            className="system-use"
            title="Total system RAM used. Process memory (proc) omits memory-mapped model files and GPU/Metal/Vulkan memory."
          >
            <div className="system-use-row">
              <span>
                RAM {(system.memory_used / 1e9).toFixed(1)}/{(system.memory_total / 1e9).toFixed(0)} GB
                {modelGb ? ` (proc ${modelGb} GB)` : ""}
              </span>
              <span>CPU {Math.round(system.cpu_percent)}%</span>
            </div>
            <div className={`ram-bar ${level}`} role="presentation">
              <div className="ram-bar-fill" style={{ width: `${pct.toFixed(1)}%` }} />
            </div>
          </div>
        );
      })()}
    </>
  );
}
