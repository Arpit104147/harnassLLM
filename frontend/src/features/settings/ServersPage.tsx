import { useState } from "react";
import type { PreflightReport, ProviderType } from "../../api/client";
import type { Harness } from "../../state/useHarness";
import type { PageProps } from "./draft";
import { SettingRow } from "./SettingRow";

const SOURCES: { id: ProviderType; name: string; hint?: string }[] = [
  { id: "llamacpp", name: "Built-in engine", hint: "Runs models on this computer" },
  { id: "lmstudio", name: "LM Studio" },
  { id: "unsloth", name: "Unsloth Studio" },
  { id: "openai_compat", name: "Another server or a cloud service" },
];

/** Whether what is typed as an address leads away from this computer. */
function isRemote(address: string) {
  try {
    const { hostname } = new URL(address.includes("://") ? address : `http://${address}`);
    return !/^(localhost|\[::1\]|127(\.\d+){3})?$/.test(hostname);
  } catch {
    return false;
  }
}

export function ServersPage({
  draft,
  set,
  h,
  source,
  looking,
  choose,
  onError,
  onEnginePage,
}: PageProps & {
  h: Harness;
  source: ProviderType;
  looking: boolean;
  choose: (id: ProviderType) => void;
  onError: (err: unknown) => void;
  onEnginePage: () => void;
}) {
  const [report, setReport] = useState<PreflightReport | null>(null);
  const found = h.models.length === 1 ? "1 model" : `${h.models.length} models`;
  const state = looking ? "Looking" : h.modelsError ? "Does not answer" : found;

  const address = (key: "lmstudio_url" | "unsloth_url" | "custom_url") => (
    <>
      <SettingRow name="Address">
        {(id) => (
          <input
            id={id}
            type="url"
            className="input-line mono"
            value={draft[key]}
            onChange={(e) => set({ [key]: e.target.value })}
          />
        )}
      </SettingRow>
      {isRemote(draft[key]) && <p className="model-source-note warn-text">Your chats are sent to this address.</p>}
    </>
  );
  const secret = (key: "unsloth_api_key" | "custom_api_key", hint: string, empty = "") => {
    const preview = h.settings?.[`${key}_preview`] ?? "";
    return (
      <SettingRow name="Key" hint={hint}>
        {(id, hintId) => (
          <input
            id={id}
            aria-describedby={hintId}
            type="password"
            autoComplete="off"
            className="input-line mono"
            placeholder={["", "none"].includes(preview) ? empty : `Saved: ${preview}`}
            value={draft[key]}
            onChange={(e) => set({ [key]: e.target.value })}
          />
        )}
      </SettingRow>
    );
  };

  const more: Record<ProviderType, React.ReactNode> = {
    llamacpp: (
      <button type="button" className="text-link" onClick={onEnginePage}>
        Engine and models
      </button>
    ),
    lmstudio: address("lmstudio_url"),
    unsloth: (
      <>
        {address("unsloth_url")}
        {secret("unsloth_api_key", "Settings, then API, in Unsloth Studio", "sk-unsloth-…")}
      </>
    ),
    openai_compat: (
      <>
        {address("custom_url")}
        {secret("custom_api_key", "Leave empty if it needs none")}
        <p className="model-source-note">
          Works with everything that speaks the OpenAI format, such as llama-server, vLLM, Ollama and most cloud
          services.
        </p>
      </>
    ),
  };

  return (
    <>
      <fieldset className="model-sources" aria-label="Get models from">
        {SOURCES.map(({ id, name, hint }) => (
          <div key={id} className="model-source">
            <div className="model-source-row">
              <label>
                <input
                  type="radio"
                  className="ui-radio"
                  name="model-source"
                  aria-label={name}
                  checked={source === id}
                  onChange={() => {
                    setReport(null);
                    choose(id);
                  }}
                />
                <span>
                  {name}
                  {hint && <small>{hint}</small>}
                </span>
              </label>
              {source === id && (
                <span role="status" className={`model-source-state ${state === "Does not answer" ? "error-text" : ""}`}>
                  {state}
                </span>
              )}
            </div>
            {source === id && <div className="model-source-more">{more[id]}</div>}
          </div>
        ))}
      </fieldset>
      <div>
        <button
          type="button"
          className="btn plain check-model"
          disabled={!h.activeModelId}
          onClick={() => {
            h.client?.preflight(h.provider, h.activeModelId).then(setReport).catch(onError);
          }}
        >
          Check the current model
        </button>
        {report && (
          <div className="check-report" role="status">
            <strong>
              {!report.ok ? "Not ready yet" : report.warnings?.length ? "Works, with remarks" : "Ready to use"}
            </strong>
            {[...(report.warnings ?? []), ...(report.recommendations ?? [])].map((line) => (
              <p key={line}>{line}</p>
            ))}
          </div>
        )}
      </div>
    </>
  );
}
