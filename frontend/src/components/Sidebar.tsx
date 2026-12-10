import { useEffect, useMemo, useRef, useState } from "react";
import {
  BookOpen,
  Check,
  FolderOpen,
  Moon,
  Plus,
  RefreshCw,
  Settings,
  Sun,
} from "lucide-react";
import type { LoadedModelInfo, ProviderType, SessionInfo } from "../api/client";
import {
  findMatchingModel,
  formatContextLen,
  getModelCapabilities,
  isIgpuCtxWarning,
  RECOMMENDED_LOCAL_MODELS,
} from "../utils/modelMeta";

interface SidebarProps {
  workspaceRoot: string;
  onChangeWorkspace: (ws: string) => void;
  onPickFolderDesktop: () => void;
  provider: ProviderType;
  onChangeProvider: (p: ProviderType) => void;
  models: LoadedModelInfo[];
  modelsError: string | null;
  activeModelId: string;
  onSelectModel: (modelId: string) => void;
  onRefreshModels: () => void;
  onLoadModel?: (modelId: string) => Promise<void>;
  loadingModelId?: string | null;
  sessions: SessionInfo[];
  activeSessionId: string | null;
  onSelectSession: (s: SessionInfo) => void;
  onNewSession: () => void;
  onOpenSkills: () => void;
  onOpenSettings: () => void;
  theme: "light" | "dark";
  onToggleTheme: () => void;
}

export function Sidebar({
  workspaceRoot,
  onChangeWorkspace,
  onPickFolderDesktop,
  provider,
  onChangeProvider,
  models,
  modelsError,
  activeModelId,
  onSelectModel,
  onRefreshModels,
  onLoadModel,
  loadingModelId = null,
  sessions,
  activeSessionId,
  onSelectSession,
  onNewSession,
  onOpenSkills,
  onOpenSettings,
  theme,
  onToggleTheme,
}: SidebarProps) {
  const [search, setSearch] = useState("");
  const [wsDraft, setWsDraft] = useState(workspaceRoot);
  const [wsBrowserHint, setWsBrowserHint] = useState(false);
  const wsInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    setWsDraft(workspaceRoot);
    setWsBrowserHint(false);
  }, [workspaceRoot]);

  const wsDirty = wsDraft.trim().length > 0 && wsDraft.trim() !== workspaceRoot;

  const filteredSessions = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return sessions;
    return sessions.filter(
      (s) =>
        s.title.toLowerCase().includes(q) ||
        s.active_model_id.toLowerCase().includes(q) ||
        s.workspace_root.toLowerCase().includes(q),
    );
  }, [sessions, search]);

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

  return (
    <aside className="sidebar" aria-label="Workspace and Sessions Sidebar">
      <div className="sidebar-head">
        <div className="brand-mark">
          <span className="brand-dot" />
          <span>harnassLLM</span>
        </div>
        <button
          type="button"
          className="icon-btn primary"
          onClick={onNewSession}
          title="New session"
        >
          <Plus size={14} />
          New
        </button>
      </div>

      {/* Workspace Picker */}
      <div className="sidebar-section">
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
          }}
        >
          <span className="section-label">Workspace</span>
          <button
            type="button"
            className="icon-btn"
            onClick={() => {
              if (typeof window !== "undefined" && window.__TAURI_INTERNALS__) {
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
            setWsBrowserHint(false);
            onChangeWorkspace(wsDraft.trim() || workspaceRoot);
          }}
          style={{ display: "flex", gap: 4 }}
        >
          <input
            ref={wsInputRef}
            type="text"
            className="input-line mono"
            style={{ fontSize: 11.5 }}
            value={wsDraft}
            title={workspaceRoot}
            onChange={(e) => {
              setWsDraft(e.target.value);
              if (wsBrowserHint) setWsBrowserHint(false);
            }}
            aria-label="Workspace path"
          />
          {wsDirty && (
            <button
              type="submit"
              className="icon-btn primary"
              title="Apply workspace path"
              aria-label="Apply workspace path"
            >
              <Check size={12} />
            </button>
          )}
        </form>
        {wsBrowserHint && (
          <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
            Type folder path &amp; press Enter (native picker runs in Tauri desktop app).
          </div>
        )}
      </div>

      {/* Provider & 5-Model Switcher */}
      <div className="sidebar-section">
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
          }}
        >
          <span className="section-label">Provider & Local MoE</span>
          <button
            type="button"
            className="icon-btn"
            onClick={onRefreshModels}
            title="Refresh loaded models"
          >
            <RefreshCw size={12} />
          </button>
        </div>

        <select
          className="input-line"
          value={provider}
          onChange={(e) => onChangeProvider(e.target.value as ProviderType)}
          aria-label="Inference provider"
        >
          <option value="lmstudio">LM Studio (localhost:1234)</option>
          <option value="unsloth">Unsloth Studio (localhost:8000)</option>
          <option value="openai_compat">OpenAI-Compatible Local</option>
        </select>

        <select
          className="input-line mono"
          style={{ fontSize: 11.5 }}
          value={activeModelId}
          title={activeModelId}
          onChange={(e) => onSelectModel(e.target.value)}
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

        {selectedModelInfo &&
          !selectedModelInfo.is_loaded &&
          provider === "lmstudio" &&
          onLoadModel && (
            <button
              type="button"
              className="icon-btn primary"
              style={{ width: "100%" }}
              disabled={loadingModelId === selectedModelInfo.model_id}
              onClick={() => void onLoadModel(selectedModelInfo.model_id)}
              title="Load this downloaded model into LM Studio at safe 24k iGPU context with Flash Attention"
            >
              {loadingModelId === selectedModelInfo.model_id
                ? "Loading into LM Studio..."
                : "Load in LM Studio (24k ctx)"}
            </button>
          )}

        {modelsError && (
          <div style={{ fontSize: 11.5, color: "var(--warn)" }}>
            Engine offline: start LM Studio or Unsloth Studio server ({modelsError}).
          </div>
        )}
      </div>

      {/* Searchable Sessions */}
      <div className="sidebar-section" style={{ borderBottom: "none", paddingBottom: 4 }}>
        <span className="section-label">Sessions</span>
        <input
          type="text"
          className="input-line"
          placeholder="Search sessions..."
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          aria-label="Search sessions"
        />
      </div>

      <div className="session-list">
        {filteredSessions.length === 0 ? (
          <div style={{ padding: 10, fontSize: 12, color: "var(--text-muted)" }}>
            No sessions yet.
          </div>
        ) : (
          filteredSessions.map((s) => (
            <button
              key={s.id}
              type="button"
              className={`session-row ${s.id === activeSessionId ? "active" : ""}`}
              onClick={() => onSelectSession(s)}
            >
              <span className="session-title">{s.title || "Untitled"}</span>
              <span className="session-sub mono">
                {s.active_model_id.split("/").pop()}
              </span>
            </button>
          ))
        )}
      </div>

      <div className="sidebar-foot">
        <button type="button" className="icon-btn" onClick={onOpenSkills}>
          <BookOpen size={13} />
          Skills
        </button>
        <button type="button" className="icon-btn" onClick={onOpenSettings}>
          <Settings size={13} />
          Settings
        </button>
        <button
          type="button"
          className="icon-btn"
          onClick={onToggleTheme}
          title={`Switch to ${theme === "light" ? "dark" : "light"} theme`}
          aria-label="Toggle theme"
        >
          {theme === "light" ? <Moon size={13} /> : <Sun size={13} />}
        </button>
      </div>
    </aside>
  );
}
