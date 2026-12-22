import type { Harness } from "../../state/useHarness";
import { modelName } from "../../utils/describe";
import { formatContext } from "../../utils/models";

/** The model in use and whether it is ready, at the bottom of the sidebar. */
export function EngineCard({ h, onSetUp }: { h: Harness; onSetUp: () => void }) {
  const { model, activeModelId, loadingModelId } = h;
  if (h.modelsError || (!model && h.models.length === 0)) {
    return (
      <div className="engine-card">
        <span className="live-dot off" />
        <div className="engine-text">
          <strong>No model server</strong>
          <span className="muted">Start LM Studio, or choose another</span>
        </div>
        <button type="button" className="btn" onClick={onSetUp}>
          Set up
        </button>
      </div>
    );
  }
  const loading = loadingModelId !== null;
  const facts = [
    model?.context_length && `${formatContext(model.context_length)} context`,
    model?.approx_ram_gb && `${model.approx_ram_gb} GB`,
  ].filter(Boolean);
  return (
    <div className="engine-card">
      <span className={`live-dot ${loading ? "approval" : model?.is_loaded ? "running" : "off"}`} />
      <div className="engine-text">
        <strong title={activeModelId}>{modelName(activeModelId) || "Choose a model"}</strong>
        <span className="muted">
          {loading ? "Loading, this can take a minute" : model?.is_loaded ? facts.join(" · ") || "Loaded" : "Not loaded"}
        </span>
      </div>
      {model && !model.is_loaded && h.provider === "lmstudio" && (
        <button
          type="button"
          className="btn"
          disabled={loading}
          onClick={() => void h.loadModel(model.model_id)}
        >
          Load
        </button>
      )}
    </div>
  );
}
