import { useEffect, useState } from "react";
import { Trash2, X } from "lucide-react";
import type {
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

export function SettingsModal({
  open,
  settings,
  workspaceRoot = "",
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
  settings: RuntimeSettingsResponse | null;
  workspaceRoot?: string;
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
  const [savingPrompts, setSavingPrompts] = useState(false);
  const [promptsStatus, setPromptsStatus] = useState("");

  useEffect(() => {
    if (settings) {
      setDraft({
        default_provider: settings.default_provider,
        lmstudio_url: settings.lmstudio_url,
        unsloth_url: settings.unsloth_url,
        prefer_anthropic_endpoint: settings.prefer_anthropic_endpoint,
        soft_token_cap: settings.soft_token_cap,
        rollover_floor_tokens: settings.rollover_floor_tokens,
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
  }, [open, workspaceRoot]);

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

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal-panel"
        role="dialog"
        aria-label="Settings"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-head">
          <strong>harnassLLM Settings</strong>
          <button type="button" className="icon-btn" onClick={onClose}>
            <X size={14} />
          </button>
        </div>

        <div className="modal-content">
          {/* Per-Project Agent Rules & Brief */}
          <div
            style={{
              display: "flex",
              flexDirection: "column",
              gap: 8,
              paddingBottom: 12,
              borderBottom: "1px solid var(--border-hairline)",
            }}
          >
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
                  ~{estPromptTokens} tok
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

          <div className="section-label">Global Engine & Safety Settings</div>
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
                placeholder="Optional sk-unsloth-..."
                value={draft.unsloth_api_key || ""}
                onChange={(e) =>
                  setDraft({ ...draft, unsloth_api_key: e.target.value })
                }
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

          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <button
              type="button"
              className="icon-btn primary"
              disabled={saving}
              onClick={() => {
                setSaving(true);
                const jobs: Promise<void>[] = [onSaveSettings(draft)];
                if (promptsDirty && onSaveProjectPrompts) {
                  jobs.push(
                    onSaveProjectPrompts({
                      project_rules: rulesDraft,
                      project_brief: briefDraft,
                    }).then(() => setPromptsStatus("Saved for this project.")),
                  );
                }
                void Promise.all(jobs).finally(() => setSaving(false));
              }}
            >
              {saving ? "Saving..." : "Save Settings"}
            </button>
            <button type="button" className="icon-btn" onClick={onRunPreflight}>
              Run iGPU Preflight
            </button>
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

          <div>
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
  const [status, setStatus] = useState("");

  useEffect(() => {
    if (current) setContent(current.raw_markdown);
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
                  setStatus("");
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
                  void onSaveSkill(current.name, content, scope).then(() =>
                    setStatus("Saved."),
                  );
                }}
              >
                Save Skill
              </button>
              {status && (
                <span style={{ fontSize: 12, color: "var(--ok)" }}>{status}</span>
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
