import { useEffect, useMemo, useRef, useState } from "react";
import {
  Check,
  Cpu,
  FolderOpen,
  RefreshCw,
  Shield,
  Sliders,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import type {
  LoadedModelInfo,
  PreflightReport,
  ProjectPromptsResponse,
  ProviderType,
  RolloverMode,
  RuntimeSettingsResponse,
  SkillDocument,
  StoredPermissionRule,
  TerminalMode,
  UpdateSettingsRequest,
} from "../api/client";
import {
  findMatchingModel,
  formatContextLen,
  getModelCapabilities,
  isIgpuCtxWarning,
  RECOMMENDED_LOCAL_MODELS,
} from "../utils/modelMeta";
import { sameWorkspace, workspaceDisplayName } from "../utils/workspace";

export interface PaletteAction {
  id: string;
  label: string;
  hint?: string;
  run: () => void;
}

export function CommandPaletteModal({
  open,
  actions,
  onClose,
}: {
  open: boolean;
  actions: PaletteAction[];
  onClose: () => void;
}) {
  const [query, setQuery] = useState("");
  useEffect(() => {
    if (!open) setQuery("");
  }, [open]);
  if (!open) return null;

  const q = query.trim().toLowerCase();
  const filtered = q
    ? actions.filter(
        (a) =>
          a.label.toLowerCase().includes(q) ||
          (a.hint || "").toLowerCase().includes(q),
      )
    : actions;

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal-panel"
        role="dialog"
        aria-label="Command Palette"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-head">
          <input
            type="text"
            className="input-line"
            autoFocus
            placeholder="Type a command or action..."
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") onClose();
              if (e.key === "Enter" && filtered[0]) {
                filtered[0].run();
                onClose();
              }
            }}
          />
        </div>
        <div className="modal-content" style={{ gap: 4 }}>
          {filtered.map((item) => (
            <button
              key={item.id}
              type="button"
              className="popover-item"
              onClick={() => {
                item.run();
                onClose();
              }}
            >
              <span>{item.label}</span>
              {item.hint && (
                <span className="mono" style={{ color: "var(--text-muted)" }}>
                  {item.hint}
                </span>
              )}
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}

export type SettingsSection = "workspace" | "provider" | "prompts" | "engine";

export function SettingsModal({
  open,
  initialSection = null,
  settings,
  workspaceRoot = "",
  workspaces = [],
  onChangeWorkspace,
  onRemoveWorkspace,
  onPickFolderDesktop,
  provider = "lmstudio",
  onChangeProvider,
  models = [],
  modelsError = null,
  activeModelId = "",
  onSelectModel,
  onRefreshModels,
  onLoadModel,
  loadingModelId = null,
  projectPrompts = null,
  rules,
  preflight,
  onRunPreflight,
  onSaveSettings,
  onSaveProjectPrompts,
  onRevokeRule,
  onClose,
}: {
  open: boolean;
  initialSection?: SettingsSection | null;
  settings: RuntimeSettingsResponse | null;
  workspaceRoot?: string;
  workspaces?: string[];
  onChangeWorkspace?: (ws: string) => Promise<void> | void;
  onRemoveWorkspace?: (ws: string) => Promise<void> | void;
  onPickFolderDesktop?: () => void;
  provider?: ProviderType;
  onChangeProvider?: (p: ProviderType) => void;
  models?: LoadedModelInfo[];
  modelsError?: string | null;
  activeModelId?: string;
  onSelectModel?: (modelId: string) => void;
  onRefreshModels?: () => void;
  onLoadModel?: (modelId: string) => Promise<void>;
  loadingModelId?: string | null;
  projectPrompts?: ProjectPromptsResponse | null;
  rules: StoredPermissionRule[];
  preflight: PreflightReport | null;
  onRunPreflight: () => void;
  onSaveSettings: (patch: UpdateSettingsRequest) => Promise<void>;
  onSaveProjectPrompts?: (patch: {
    project_rules: string;
    project_brief: string;
  }) => Promise<void>;
  onRevokeRule: (ruleId: number) => Promise<void>;
  onClose: () => void;
}) {
  const [draft, setDraft] = useState<UpdateSettingsRequest>({});
  const [rulesDraft, setRulesDraft] = useState("");
  const [briefDraft, setBriefDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [settingsStatus, setSettingsStatus] = useState<{ ok: boolean; text: string } | null>(null);
  const [savingPrompts, setSavingPrompts] = useState(false);
  const [promptsStatus, setPromptsStatus] = useState("");

  const [wsDraft, setWsDraft] = useState(workspaceRoot);
  const [wsBrowserHint, setWsBrowserHint] = useState(false);
  const [wsBusy, setWsBusy] = useState(false);
  const [wsError, setWsError] = useState("");
  const [confirmRemoveWs, setConfirmRemoveWs] = useState<string | null>(null);

  const wsInputRef = useRef<HTMLInputElement | null>(null);
  const wsSectionRef = useRef<HTMLDivElement | null>(null);
  const providerSectionRef = useRef<HTMLDivElement | null>(null);
  const promptsSectionRef = useRef<HTMLDivElement | null>(null);
  const engineSectionRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (settings) {
      setDraft({
        default_provider: settings.default_provider,
        lmstudio_url: settings.lmstudio_url,
        unsloth_url: settings.unsloth_url,
        prefer_anthropic_endpoint: settings.prefer_anthropic_endpoint,
        soft_token_cap: settings.soft_token_cap,
        rollover_floor_tokens: settings.rollover_floor_tokens,
        max_output_tokens: settings.max_output_tokens,
        rollover_mode: settings.rollover_mode,
        terminal_mode: settings.terminal_mode,
        auto_index_graph: settings.auto_index_graph,
      });
    }
  }, [settings, open]);

  useEffect(() => {
    setRulesDraft(projectPrompts?.project_rules ?? "");
    setBriefDraft(projectPrompts?.project_brief ?? "");
  }, [projectPrompts?.project_rules, projectPrompts?.project_brief, open, workspaceRoot]);

  useEffect(() => {
    setPromptsStatus("");
    setWsDraft(workspaceRoot);
    setWsBrowserHint(false);
    setWsError("");
    setConfirmRemoveWs(null);
  }, [open, workspaceRoot]);

  useEffect(() => {
    if (!open) setSettingsStatus(null);
  }, [open]);

  const scrollToSection = (sec: SettingsSection) => {
    const map: Record<SettingsSection, HTMLDivElement | null> = {
      workspace: wsSectionRef.current,
      provider: providerSectionRef.current,
      prompts: promptsSectionRef.current,
      engine: engineSectionRef.current,
    };
    const target = map[sec];
    if (target && typeof target.scrollIntoView === "function") {
      target.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  };

  useEffect(() => {
    if (!open || !initialSection) return;
    scrollToSection(initialSection);
  }, [open, initialSection]);

  const selectedModelInfo = findMatchingModel(models, activeModelId);
  const caps = getModelCapabilities(activeModelId, selectedModelInfo);
  const ctxDanger = isIgpuCtxWarning(selectedModelInfo?.context_length);

  const modelOptions = useMemo(() => {
    if (models.length > 0) {
      const ids = new Set(models.map((m) => m.model_id));
      if (activeModelId && !findMatchingModel(models, activeModelId)) {
        ids.add(activeModelId);
      }
      return Array.from(ids);
    }
    const ids = new Set<string>(RECOMMENDED_LOCAL_MODELS);
    if (activeModelId) ids.add(activeModelId);
    return Array.from(ids);
  }, [models, activeModelId]);

  const knownWorkspaces = useMemo(() => {
    const out: string[] = [];
    const seen = new Set<string>();
    const add = (w?: string) => {
      const cleaned = (w || "").trim();
      if (!cleaned || seen.has(cleaned)) return;
      seen.add(cleaned);
      out.push(cleaned);
    };
    add(workspaceRoot);
    for (const w of workspaces) add(w);
    return out;
  }, [workspaces, workspaceRoot]);

  if (!open) return null;

  const estPromptTokens =
    rulesDraft.trim() || briefDraft.trim()
      ? Math.ceil(
          (rulesDraft.trim().length +
            briefDraft.trim().length +
            (briefDraft.trim() ? 18 : 0) +
            (rulesDraft.trim() ? 32 : 0)) /
            3.7,
        )
      : 0;
  const promptsDirty =
    rulesDraft !== (projectPrompts?.project_rules ?? "") ||
    briefDraft !== (projectPrompts?.project_brief ?? "");
  const wsDirty =
    wsDraft.trim().length > 0 && !sameWorkspace(wsDraft.trim(), workspaceRoot);

  const applyWorkspacePath = async (rawPath: string) => {
    const target = rawPath.trim() || workspaceRoot;
    if (!target || !onChangeWorkspace) return;
    setWsError("");
    setWsBusy(true);
    try {
      await onChangeWorkspace(target);
      setWsBrowserHint(false);
    } catch (err) {
      setWsError(err instanceof Error ? err.message : String(err));
    } finally {
      setWsBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal-panel settings-modal-panel"
        role="dialog"
        aria-label="Settings"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-head">
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <Sliders size={15} />
            <strong>harnassLLM Settings</strong>
          </div>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="Close Settings">
            <X size={14} />
          </button>
        </div>

        <div className="settings-nav-bar">
          <button
            type="button"
            className="settings-nav-pill"
            onClick={() => scrollToSection("workspace")}
          >
            <FolderOpen size={12} />
            Workspace
          </button>
          <button
            type="button"
            className="settings-nav-pill"
            onClick={() => scrollToSection("provider")}
          >
            <Cpu size={12} />
            Provider &amp; Local MoE
          </button>
          <button
            type="button"
            className="settings-nav-pill"
            onClick={() => scrollToSection("prompts")}
          >
            <Sparkles size={12} />
            Project Prompts
          </button>
          <button
            type="button"
            className="settings-nav-pill"
            onClick={() => scrollToSection("engine")}
          >
            <Shield size={12} />
            Engine &amp; Safety
          </button>
        </div>

        <div className="modal-content">
          {/* 1. Workspace Location Decider */}
          <div ref={wsSectionRef} className="settings-card">
            <div className="settings-card-head">
              <span className="section-label">Workspace Location Decider</span>
              <button
                type="button"
                className="icon-btn"
                onClick={() => {
                  if (typeof window !== "undefined" && window.__TAURI_INTERNALS__ && onPickFolderDesktop) {
                    onPickFolderDesktop();
                  } else {
                    wsInputRef.current?.focus();
                    wsInputRef.current?.select();
                    setWsBrowserHint(true);
                  }
                }}
                title="Choose workspace folder"
              >
                <FolderOpen size={12} />
                Open
              </button>
            </div>

            <form
              onSubmit={(e) => {
                e.preventDefault();
                void applyWorkspacePath(wsDraft);
              }}
              style={{ display: "flex", gap: 6, alignItems: "center" }}
            >
              <input
                ref={wsInputRef}
                type="text"
                className="input-line mono"
                style={{ fontSize: 12 }}
                value={wsDraft}
                placeholder="/path/to/your/project"
                onChange={(e) => {
                  setWsDraft(e.target.value);
                  if (wsBrowserHint) setWsBrowserHint(false);
                  if (wsError) setWsError("");
                }}
                aria-label="Workspace path"
              />
              {wsDirty && (
                <button
                  type="submit"
                  className="icon-btn primary"
                  disabled={wsBusy}
                  title="Apply workspace path"
                  aria-label="Apply workspace path"
                >
                  <Check size={12} />
                  {wsBusy ? "Opening..." : "Apply"}
                </button>
              )}
            </form>

            {wsBrowserHint && (
              <div style={{ fontSize: 11.5, color: "var(--text-muted)" }}>
                Type folder path &amp; press Enter (native picker runs in Tauri desktop app).
              </div>
            )}
            {wsError && (
              <div style={{ fontSize: 12, color: "var(--err)" }}>{wsError}</div>
            )}

            {knownWorkspaces.length > 0 && (
              <div className="ws-settings-list">
                {knownWorkspaces.map((ws) => {
                  const isActive = sameWorkspace(ws, workspaceRoot);
                  return (
                    <div
                      key={ws}
                      className={`ws-settings-row ${isActive ? "active" : ""}`}
                    >
                      <button
                        type="button"
                        className="ws-settings-select"
                        onClick={() => void applyWorkspacePath(ws)}
                        title={ws}
                      >
                        <span className="ws-settings-name">{workspaceDisplayName(ws)}</span>
                        <span className="ws-settings-path mono">{ws}</span>
                      </button>
                      <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                        {isActive && <span className="pill ok">Active</span>}
                        {knownWorkspaces.length > 1 && onRemoveWorkspace && (
                          confirmRemoveWs === ws ? (
                            <div className="session-delete-confirm">
                              <button
                                type="button"
                                className="session-confirm-yes"
                                disabled={wsBusy}
                                aria-label={`Confirm remove workspace ${workspaceDisplayName(ws)}`}
                                title="Confirm delete workspace & its chats (keeps project files on disk)"
                                onClick={() => {
                                  setWsError("");
                                  setWsBusy(true);
                                  void Promise.resolve(onRemoveWorkspace(ws))
                                    .catch((err) =>
                                      setWsError(err instanceof Error ? err.message : String(err)),
                                    )
                                    .finally(() => {
                                      setWsBusy(false);
                                      setConfirmRemoveWs(null);
                                    });
                                }}
                              >
                                <Check size={12} />
                                {wsBusy ? "..." : "Del"}
                              </button>
                              <button
                                type="button"
                                className="session-confirm-no"
                                disabled={wsBusy}
                                aria-label={`Cancel remove workspace ${workspaceDisplayName(ws)}`}
                                onClick={() => setConfirmRemoveWs(null)}
                              >
                                <X size={12} />
                              </button>
                            </div>
                          ) : (
                            <button
                              type="button"
                              className="icon-btn"
                              style={{ padding: "3px 6px" }}
                              onClick={() => setConfirmRemoveWs(ws)}
                              aria-label={`Remove workspace ${workspaceDisplayName(ws)}`}
                              title="Delete workspace & its chats (keeps project files on disk)"
                            >
                              <Trash2 size={12} />
                            </button>
                          )
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {/* 2. Provider & Local MoE */}
          <div ref={providerSectionRef} className="settings-card">
            <div className="settings-card-head">
              <span className="section-label">Provider &amp; Local MoE</span>
              {onRefreshModels && (
                <button
                  type="button"
                  className="icon-btn"
                  onClick={onRefreshModels}
                  title="Refresh loaded models"
                >
                  <RefreshCw size={12} />
                  Refresh
                </button>
              )}
            </div>

            <div style={{ display: "grid", gridTemplateColumns: "220px minmax(0, 1fr)", gap: 8 }}>
              <select
                className="input-line"
                value={provider}
                onChange={(e) => onChangeProvider?.(e.target.value as ProviderType)}
                aria-label="Inference provider"
              >
                <option value="lmstudio">LM Studio (localhost:1234)</option>
                <option value="unsloth">Unsloth Studio (127.0.0.1:8888)</option>
                <option value="openai_compat">OpenAI-Compatible Local</option>
              </select>

              <select
                className="input-line mono"
                style={{ fontSize: 12 }}
                value={activeModelId}
                title={activeModelId}
                onChange={(e) => onSelectModel?.(e.target.value)}
                aria-label="Active model selector"
              >
                {modelOptions.map((id) => {
                  const found = findMatchingModel(models, id);
                  const tag = found ? (found.is_loaded ? "●" : "○") : "◇";
                  const suffix = found?.context_length
                    ? ` (${formatContextLen(found.context_length)})`
                    : "";
                  return (
                    <option key={id} value={id}>
                      {tag} {id}
                      {suffix}
                    </option>
                  );
                })}
              </select>
            </div>

            <div className="model-meta-row">
              <span
                className={`pill ${selectedModelInfo ? (selectedModelInfo.is_loaded ? "ok" : "warn") : ""}`}
                title="Model runtime load status in active provider"
              >
                {selectedModelInfo
                  ? selectedModelInfo.is_loaded
                    ? "● Loaded"
                    : "○ On-Disk"
                  : "◇ Preset"}
              </span>
              <span className="pill">{caps.label}</span>
              <span className="pill">{caps.ramHint}</span>
              {selectedModelInfo?.context_length && (
                <span className={`pill ${ctxDanger ? "warn" : "ok"}`}>
                  {formatContextLen(selectedModelInfo.context_length)}
                  {ctxDanger ? " · iGPU >32k!" : ""}
                </span>
              )}
              <span
                className="pill mono"
                title={
                  caps.capabilitySource === "api"
                    ? "Reasoning modes returned live from engine /api/v1/models"
                    : "Predefined dialect profile (engine API did not advertise reasoning capabilities)"
                }
              >
                {caps.reasoningUiMode === "slider"
                  ? `Effort: ${caps.reasoningLevels[0]}..${caps.reasoningLevels[caps.reasoningLevels.length - 1]}`
                  : "Thinking btn"}{" "}
                · {caps.capabilitySource === "api" ? "API" : "Profile"}
              </span>
            </div>

            {selectedModelInfo?.igpu_warning && (
              <div style={{ fontSize: 12, color: "var(--warn)" }}>
                {selectedModelInfo.igpu_warning}
              </div>
            )}

            {selectedModelInfo &&
              !selectedModelInfo.is_loaded &&
              provider === "lmstudio" &&
              onLoadModel && (
                <div>
                  <button
                    type="button"
                    className="icon-btn primary"
                    disabled={loadingModelId === selectedModelInfo.model_id}
                    onClick={() => void onLoadModel(selectedModelInfo.model_id)}
                    title="Load this downloaded model into LM Studio at safe 24k iGPU context with Flash Attention"
                  >
                    {loadingModelId === selectedModelInfo.model_id
                      ? "Loading into LM Studio..."
                      : "Load in LM Studio (24k ctx)"}
                  </button>
                </div>
              )}

            {provider === "unsloth" && (() => {
              const hasSavedKey =
                Boolean(settings?.unsloth_api_key_preview) &&
                settings?.unsloth_api_key_preview !== "none";
              const needsGuidance = !hasSavedKey || Boolean(modelsError);
              return (
                <div
                  style={{
                    display: "flex",
                    flexDirection: "column",
                    gap: 6,
                    padding: "8px 10px",
                    borderRadius: 6,
                    background: "var(--bg-elevated)",
                    border: "1px solid var(--border-hairline)",
                    fontSize: 11.5,
                    color: "var(--text-secondary)",
                  }}
                >
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 8,
                    }}
                  >
                    <span>
                      URL:{" "}
                      <code className="mono">{settings?.unsloth_url || "http://127.0.0.1:8888"}</code>{" "}
                      · Key:{" "}
                      <code className="mono">{settings?.unsloth_api_key_preview || "not set"}</code>
                    </span>
                    <button
                      type="button"
                      className="icon-btn"
                      style={{ flexShrink: 0, fontSize: 11 }}
                      onClick={() => scrollToSection("engine")}
                    >
                      Configure Unsloth URL &amp; Key ↓
                    </button>
                  </div>
                  {needsGuidance && (
                    <div>
                      Use port 8888 and paste your <code className="mono">sk-unsloth-...</code> key
                      from Unsloth Studio Settings → API.
                    </div>
                  )}
                </div>
              );
            })()}

            {modelsError && (
              <div style={{ fontSize: 12, color: "var(--warn)" }}>
                Connection failed ({modelsError}).
              </div>
            )}
          </div>

          {/* 3. Per-Project Agent Rules & Brief */}
          <div ref={promptsSectionRef} className="settings-card">
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                gap: 8,
                flexWrap: "wrap",
              }}
            >
              <span className="section-label">Project Agent Prompts (Per-Workspace)</span>
              <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                {(workspaceRoot || projectPrompts?.workspace_root) && (
                  <span
                    className="pill mono"
                    title="Stored independently inside this project's .harness/ directory"
                  >
                    {workspaceRoot || projectPrompts?.workspace_root}
                  </span>
                )}
                <span
                  className="pill mono"
                  title="Estimated Slot 3 prompt tokens added in agent mode (0 in Chat-Only)"
                >
                  est. {estPromptTokens} tok
                </span>
              </div>
            </div>

            <label style={{ fontSize: 12 }}>
              <span className="section-label">
                1. Agent Project Rules Prompt (.harness/PROJECT_RULES.md)
              </span>
              <textarea
                rows={3}
                className="input-line mono"
                aria-label="Agent Project Rules Prompt"
                placeholder="Strict rules for this project (e.g., always run pytest after edits, never touch migrations/, keep functions short)."
                value={rulesDraft}
                onChange={(e) => {
                  setRulesDraft(e.target.value);
                  setPromptsStatus("");
                }}
              />
            </label>

            <label style={{ fontSize: 12 }}>
              <span className="section-label">
                2. Agent Project Brief (.harness/PROJECT_BRIEF.md)
              </span>
              <textarea
                rows={3}
                className="input-line mono"
                aria-label="Agent Project Brief"
                placeholder="What this project is about & how the agent should behave here (e.g., FastAPI + React app; explain tradeoffs first, prefer minimal diffs)."
                value={briefDraft}
                onChange={(e) => {
                  setBriefDraft(e.target.value);
                  setPromptsStatus("");
                }}
              />
            </label>

            <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
              <button
                type="button"
                className="icon-btn primary"
                disabled={savingPrompts || !onSaveProjectPrompts}
                onClick={() => {
                  if (!onSaveProjectPrompts) return;
                  setSavingPrompts(true);
                  void onSaveProjectPrompts({
                    project_rules: rulesDraft,
                    project_brief: briefDraft,
                  })
                    .then(() => setPromptsStatus("Saved for this project."))
                    .catch((err) =>
                      setPromptsStatus(
                        err instanceof Error ? err.message : "Failed to save project prompts.",
                      ),
                    )
                    .finally(() => setSavingPrompts(false));
                }}
              >
                {savingPrompts ? "Saving..." : "Save Project Prompts"}
              </button>
              {promptsStatus && (
                <span style={{ fontSize: 12, color: "var(--ok)" }}>{promptsStatus}</span>
              )}
            </div>
          </div>

          <div ref={engineSectionRef} className="settings-card">
            <div className="section-label">Global Engine &amp; Safety Settings</div>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
            <label style={{ fontSize: 12 }}>
              <span className="section-label">LM Studio URL</span>
              <input
                type="text"
                className="input-line mono"
                value={draft.lmstudio_url || ""}
                onChange={(e) =>
                  setDraft({ ...draft, lmstudio_url: e.target.value })
                }
              />
            </label>
            <label style={{ fontSize: 12 }}>
              <span className="section-label">Unsloth Studio URL</span>
              <input
                type="text"
                className="input-line mono"
                value={draft.unsloth_url || ""}
                onChange={(e) =>
                  setDraft({ ...draft, unsloth_url: e.target.value })
                }
              />
            </label>
            <label style={{ fontSize: 12 }}>
              <span className="section-label">
                Unsloth Key ({settings?.unsloth_api_key_preview || "none"})
              </span>
              <input
                type="password"
                className="input-line mono"
                title="Copy sk-unsloth-... from Unsloth Studio Settings -> API"
                placeholder={
                  settings?.unsloth_api_key_preview && settings.unsloth_api_key_preview !== "none"
                    ? "Saved — paste new key to replace"
                    : "Paste sk-unsloth-... key"
                }
                value={draft.unsloth_api_key || ""}
                onChange={(e) => {
                  setSettingsStatus(null);
                  setDraft({ ...draft, unsloth_api_key: e.target.value });
                }}
              />
            </label>
            <label style={{ fontSize: 12 }}>
              <span className="section-label">Default Provider</span>
              <select
                className="input-line"
                value={draft.default_provider || "lmstudio"}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    default_provider: e.target.value as ProviderType,
                  })
                }
              >
                <option value="lmstudio">LM Studio</option>
                <option value="unsloth">Unsloth Studio</option>
                <option value="openai_compat">OpenAI-Compatible</option>
              </select>
            </label>
            <label style={{ fontSize: 12 }}>
              <span className="section-label">iGPU Soft Cap (tokens)</span>
              <input
                type="number"
                className="input-line mono"
                value={draft.soft_token_cap ?? 10000}
                onChange={(e) =>
                  setDraft({ ...draft, soft_token_cap: Number(e.target.value) })
                }
              />
            </label>
            <label style={{ fontSize: 12 }}>
              <span className="section-label">Rollover Floor (tokens)</span>
              <input
                type="number"
                className="input-line mono"
                value={draft.rollover_floor_tokens ?? 2800}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    rollover_floor_tokens: Number(e.target.value),
                  })
                }
              />
            </label>
            <label style={{ fontSize: 12 }}>
              <span className="section-label">Longest answer (tokens)</span>
              <input
                type="number"
                min={256}
                className="input-line mono"
                value={draft.max_output_tokens ?? 3072}
                onChange={(e) =>
                  setDraft({ ...draft, max_output_tokens: Number(e.target.value) })
                }
              />
            </label>
            <label style={{ fontSize: 12 }}>
              <span className="section-label">Default Rollover Mode</span>
              <select
                className="input-line"
                value={draft.rollover_mode || "auto"}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    rollover_mode: e.target.value as RolloverMode,
                  })
                }
              >
                <option value="auto">Auto</option>
                <option value="ask">Ask</option>
                <option value="off">Off</option>
              </select>
            </label>
            <label style={{ fontSize: 12 }}>
              <span className="section-label">Default Terminal Mode</span>
              <select
                className="input-line"
                value={draft.terminal_mode || "advanced"}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    terminal_mode: e.target.value as TerminalMode,
                  })
                }
              >
                <option value="basic">Basic</option>
                <option value="advanced">Advanced</option>
                <option value="bypass">Bypass</option>
              </select>
            </label>
          </div>

          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <button
              type="button"
              className="icon-btn primary"
              disabled={saving}
              onClick={() => {
                setSaving(true);
                setSettingsStatus(null);
                const jobs: Promise<void>[] = [onSaveSettings(draft)];
                if (promptsDirty && onSaveProjectPrompts) {
                  jobs.push(
                    onSaveProjectPrompts({
                      project_rules: rulesDraft,
                      project_brief: briefDraft,
                    }).then(() => setPromptsStatus("Saved for this project.")),
                  );
                }
                void Promise.all(jobs)
                  .then(() => setSettingsStatus({ ok: true, text: "Settings saved." }))
                  .catch((err) =>
                    setSettingsStatus({
                      ok: false,
                      text: err instanceof Error ? err.message : "Failed to save settings.",
                    }),
                  )
                  .finally(() => setSaving(false));
              }}
            >
              {saving ? "Saving..." : "Save Settings"}
            </button>
            <button type="button" className="icon-btn" onClick={onRunPreflight}>
              Run iGPU Preflight
            </button>
            {settingsStatus && (
              <span
                style={{
                  fontSize: 12,
                  color: settingsStatus.ok ? "var(--ok)" : "var(--err)",
                }}
              >
                {settingsStatus.text}
              </span>
            )}
          </div>

          {preflight && (
            <div className="hairline-row">
              <div className="hairline-row-body" style={{ borderTop: "none" }}>
                <div>
                  Dialect: <strong>{preflight.dialect}</strong> · Loaded ctx:{" "}
                  <strong>{preflight.loaded_context_length ?? "unknown"}</strong>
                </div>
                {(preflight.warnings ?? []).map((w, i) => (
                  <div key={i} style={{ color: "var(--warn)" }}>
                    Warning: {w}
                  </div>
                ))}
                {(preflight.recommendations ?? []).map((r, i) => (
                  <div key={i}>{r}</div>
                ))}
              </div>
            </div>
          )}
          </div>

          <div className="settings-card">
            <div className="section-label" style={{ marginBottom: 6 }}>
              Saved Permission Rules ({rules.length})
            </div>
            {rules.length === 0 ? (
              <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                No persistent Always-Allow rules stored yet.
              </div>
            ) : (
              rules.map((r) => (
                <div
                  key={r.id}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    padding: "5px 8px",
                    border: "1px solid var(--border-hairline)",
                    borderRadius: 6,
                    marginBottom: 4,
                    fontSize: 12,
                  }}
                >
                  <span className="mono">
                    [{r.action}] {r.pattern}
                  </span>
                  <button
                    type="button"
                    className="icon-btn"
                    onClick={() => void onRevokeRule(r.id)}
                    title="Revoke rule"
                  >
                    <Trash2 size={12} />
                  </button>
                </div>
              ))
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

export function SkillsModal({
  open,
  skills,
  onSaveSkill,
  onClose,
}: {
  open: boolean;
  skills: SkillDocument[];
  onSaveSkill: (
    name: string,
    content: string,
    scope: "workspace" | "global",
  ) => Promise<void>;
  onClose: () => void;
}) {
  const [selectedName, setSelectedName] = useState(skills[0]?.name || "safe-edit");
  const current = skills.find((s) => s.name === selectedName) ?? skills[0];
  const [content, setContent] = useState(current?.raw_markdown || "");
  const [scope, setScope] = useState<"workspace" | "global">("workspace");
  const [status, setStatus] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    if (!open) {
      setStatus(null);
      return;
    }
    if (current) {
      setSelectedName(current.name);
      setContent(current.raw_markdown);
    }
  }, [selectedName, open, skills.length]);

  if (!open) return null;

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal-panel"
        role="dialog"
        aria-label="Markdown Skills Editor"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-head">
          <strong>Editable .md Skills (0 Static Tokens)</strong>
          <button type="button" className="icon-btn" onClick={onClose}>
            <X size={14} />
          </button>
        </div>

        <div className="modal-content">
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            {skills.map((s) => (
              <button
                key={s.name}
                type="button"
                className={`icon-btn ${s.name === current?.name ? "primary" : ""}`}
                onClick={() => {
                  setSelectedName(s.name);
                  setContent(s.raw_markdown);
                  setStatus(null);
                }}
              >
                {s.name}
              </button>
            ))}
          </div>

          <textarea
            className="input-line mono"
            rows={12}
            value={content}
            onChange={(e) => setContent(e.target.value)}
          />

          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
              <select
                className="select-pill"
                value={scope}
                onChange={(e) => setScope(e.target.value as "workspace" | "global")}
              >
                <option value="workspace">Save in .harness/skills/</option>
                <option value="global">Save in ~/.config/local-harness/skills/</option>
              </select>
              <button
                type="button"
                className="icon-btn primary"
                onClick={() => {
                  if (!current) return;
                  setStatus(null);
                  void onSaveSkill(current.name, content, scope)
                    .then(() => setStatus({ ok: true, text: "Saved." }))
                    .catch((err) =>
                      setStatus({
                        ok: false,
                        text: err instanceof Error ? err.message : "Failed to save skill.",
                      }),
                    );
                }}
              >
                Save Skill
              </button>
              {status && (
                <span
                  style={{
                    fontSize: 12,
                    color: status.ok ? "var(--ok)" : "var(--err)",
                  }}
                >
                  {status.text}
                </span>
              )}
            </div>
            <span className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
              {current?.source}
            </span>
          </div>
        </div>
      </div>
    </div>
  );
}
