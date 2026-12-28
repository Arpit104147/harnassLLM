import { useState } from "react";
import { AppWindow, Boxes, Cloud, Cpu } from "lucide-react";
import type { PreflightReport, ProviderType } from "../../api/client";
import type { Harness } from "../../state/useHarness";
import { CloudServices } from "./CloudServices";
import type { PageProps } from "./draft";
import { SettingRow } from "./SettingRow";
import "./cloud.css";

const SOURCES: { id: ProviderType; name: string; hint: string; Icon: typeof Cpu }[] = [
  { id: "llamacpp", name: "Built-in engine", hint: "On this computer", Icon: Cpu },
  { id: "lmstudio", name: "LM Studio", hint: "On this computer", Icon: Boxes },
  { id: "unsloth", name: "Unsloth Studio", hint: "On this computer", Icon: AppWindow },
  { id: "openai_compat", name: "Cloud services", hint: "On the internet, with your key", Icon: Cloud },
];
const NO_SERVER = "http://127.0.0.1:8080"; // what the app starts with

/** The computer that an address leads to, or nothing while it is not complete. */
function hostOf(address: string) {
  try {
    const { hostname } = new URL(address.includes("://") ? address : `http://${address}`);
    return /^(localhost|\[::1\]|127(\.\d+){3})?$/.test(hostname) ? "localhost" : hostname;
  } catch {
    return "";
  }
}

/** Whether what is typed as an address leads away from this computer. */
const isRemote = (address: string) => !["", "localhost"].includes(hostOf(address));

export function ServersPage({
  draft,
  set,
  h,
  source,
  looking,
  choose,
  onError,
  onEnginePage,
  withKey = false,
}: PageProps & {
  h: Harness;
  source: ProviderType;
  looking: boolean;
  choose: (id: ProviderType) => void;
  onError: (err: unknown) => void;
  onEnginePage: () => void;
  /** Somebody came to enter a key, so the cloud services are shown first */
  withKey?: boolean;
}) {
  const [report, setReport] = useState<PreflightReport | null>(null);
  // Looking at the cloud services does not switch to them yet: first one has to be connected
  const [looksAt, setLooksAt] = useState<ProviderType | null>(withKey ? "openai_compat" : null);
  const view = looksAt ?? source;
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
  const secret = (server: "unsloth" | "custom", hint: string, empty = "") => {
    const key = `${server}_api_key` as const;
    const preview = h.settings?.[`${key}_preview`] ?? "";
    const saved = !["", "none"].includes(preview);
    const moved = saved && hostOf(draft[`${server}_url`]) !== hostOf(h.settings?.[`${server}_url`] ?? "");
    return (
      <>
        <SettingRow name="Key" hint={hint}>
          {(id, hintId) => (
            <input
              id={id}
              aria-describedby={hintId}
              type="password"
              autoComplete="off"
              className="input-line mono"
              placeholder={saved ? `Saved: ${preview}` : empty}
              value={draft[key]}
              onChange={(e) => set({ [key]: e.target.value })}
            />
          )}
        </SettingRow>
        {moved && !draft[key] ? (
          <p className="model-source-note warn-text">The saved key belongs to the old address and is not sent to the new one. Enter its own key if it needs one.</p>
        ) : (
          saved && (
            <button type="button" className="text-link" onClick={() => void h.saveSettings({ [key]: "" }).catch(onError)}>
              Remove the saved key
            </button>
          )
        )}
      </>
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
        {secret("unsloth", "Settings, then API, in Unsloth Studio", "sk-unsloth-…")}
      </>
    ),
    openai_compat: (
      <>
        {h.client && (
          <CloudServices
            client={h.client}
            onChanged={(connected) => {
              setLooksAt(null);
              // The first one is connected to be used; later ones only add their models
              if (connected > 0 && source !== "openai_compat") choose("openai_compat");
              else if (source === "openai_compat") void h.refreshModels();
              if (connected === 0) setLooksAt("openai_compat");
            }}
          />
        )}
        <details className="own-server" open={draft.custom_url !== NO_SERVER || !h.client}>
          <summary>Another server, by its address</summary>
          {address("custom_url")}
          {secret("custom", "Leave empty if it needs none")}
          <p className="model-source-note">
            Your own llama-server, vLLM or Ollama, or any service that speaks the OpenAI format. Save to use it.
          </p>
        </details>
      </>
    ),
  };

  return (
    <>
      <fieldset className="model-sources" aria-label="Get models from">
        {SOURCES.map(({ id, name, hint, Icon }) => (
          <label key={id} className={`source-card ${view === id ? "on" : ""}`}>
            <input
              type="radio"
              className="ui-radio"
              name="model-source"
              aria-label={name}
              checked={view === id}
              onChange={() => {
                setReport(null);
                const nothingYet = id === "openai_compat" && !h.settings?.cloud_connected && draft.custom_url === NO_SERVER;
                setLooksAt(nothingYet ? id : null);
                if (!nothingYet) choose(id);
              }}
            />
            <Icon size={20} strokeWidth={1.7} aria-hidden="true" />
            <span className="source-name">
              <strong>{name}</strong>
              <small>{hint}</small>
            </span>
            {source === id && (
              <span role="status" className={`source-state ${state === "Does not answer" ? "error-text" : ""}`}>
                {state}
              </span>
            )}
          </label>
        ))}
      </fieldset>
      <div className="source-more">{more[view]}</div>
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
