import { type ReactNode, useEffect, useState } from "react";
import { Trash2 } from "lucide-react";
import type {
  PreflightReport,
  ProviderType,
  RolloverMode,
  RuntimeSettingsResponse,
  TerminalMode,
  UpdateSettingsRequest,
} from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import type { Harness } from "../../state/useHarness";
import { ALWAYS_SAFE, PERMISSIONS } from "../../utils/permissions";
import { findMatchingModel } from "../../utils/models";
import { workspaceDisplayName } from "../../utils/workspace";
import { ReportProblem } from "../help/ReportProblem";
import { McpPage } from "../mcp/McpPage";
import { UpdateSettings } from "../updates/UpdateSettings";
import type { AppUpdates } from "../updates/useAppUpdate";
import { doubling, SliderSetting } from "../models/load/controls";
import { ReadChatsSettings } from "./ReadChatsSettings";

export type SettingsSection =
  | "profile" | "general" | "servers" | "tools" | "project" | "length" | "permissions" | "help";

const SECTIONS: [SettingsSection, string][] = [
  ["profile", "Profile"],
  ["general", "General"],
  ["servers", "Model servers"],
  ["tools", "Extra tools (MCP)"],
  ["project", "This project"],
  ["length", "Long chats"],
  ["permissions", "Permissions"],
  ["help", "Help"],
];

const PROVIDERS: [ProviderType, string][] = [
  ["llamacpp", "Built-in engine (llama.cpp)"],
  ["lmstudio", "LM Studio"],
  ["unsloth", "Unsloth Studio"],
  ["openai_compat", "Your own server"],
];

const ACTION_WORDS: Record<string, string> = {
  fs_read: "Read",
  fs_edit: "Edit",
  cmd_exec: "Run",
  network: "Web",
  mcp_tool: "Use",
};

/** What the app starts with, and how far the sliders go. A larger number can still be typed */
const LONG_CHAT = { soft_token_cap: 10_000, rollover_floor_tokens: 2_800 };
const SLIDER_END = 100_000;
const MOST = 1_000_000;

/** The settings this window can change, as they are now. */
function editable(s: RuntimeSettingsResponse) {
  return {
    profile_name: s.profile_name ?? "",
    profile_call: s.profile_call ?? "",
    profile_work: s.profile_work ?? "",
    chat_instructions: s.chat_instructions ?? "",
    profile_in_code: s.profile_in_code ?? true,
    second_look: s.second_look ?? true,
    test_after_answer: s.test_after_answer ?? false,
    default_provider: s.default_provider,
    lmstudio_url: s.lmstudio_url,
    unsloth_url: s.unsloth_url,
    unsloth_api_key: "",
    custom_url: s.custom_url,
    custom_api_key: "",
    soft_token_cap: s.soft_token_cap,
    rollover_floor_tokens: s.rollover_floor_tokens,
    max_output_tokens: s.max_output_tokens,
    max_steps_per_turn: s.max_steps_per_turn,
    rollover_mode: s.rollover_mode,
    terminal_mode: s.terminal_mode,
    ignored_notes: s.ignored_notes ?? [],
    check_app_updates: s.check_app_updates,
    keep_read_chats: s.keep_read_chats ?? true,
    keep_read_chats_gb: s.keep_read_chats_gb ?? 4,
  };
}
type Draft = ReturnType<typeof editable>;

export function SettingsDialog({
  h,
  updates,
  section: first,
  onClose,
  onEnginePage,
}: {
  h: Harness;
  updates: AppUpdates;
  section: SettingsSection;
  onClose: () => void;
  onEnginePage: () => void;
}) {
  const [section, setSection] = useState(first);
  const [saved, setSaved] = useState<Draft | null>(h.settings && editable(h.settings));
  const [draft, setDraft] = useState<Draft | null>(saved);
  const savedPrompts = {
    project_rules: h.projectPrompts?.project_rules ?? "",
    project_brief: h.projectPrompts?.project_brief ?? "",
  };
  const [prompts, setPrompts] = useState(savedPrompts);
  const [status, setStatus] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [report, setReport] = useState<PreflightReport | null>(null);

  useEffect(() => setPrompts(savedPrompts), [h.projectPrompts]);
  if (!draft || !saved) return null;

  const set = (patch: Partial<Draft>) => {
    setDraft({ ...draft, ...patch });
    setStatus(null);
  };
  const changed = Object.fromEntries(
    Object.entries(draft).filter(([key, value]) => value !== saved[key as keyof Draft]),
  ) as UpdateSettingsRequest;
  const settingsChanged = Object.keys(changed).length > 0;
  const promptsChanged =
    prompts.project_rules !== savedPrompts.project_rules ||
    prompts.project_brief !== savedPrompts.project_brief;

  const save = async () => {
    setBusy(true);
    try {
      if (promptsChanged) await h.savePrompts(prompts);
      if (settingsChanged) await h.saveSettings(changed);
      const next = { ...draft, unsloth_api_key: "", custom_api_key: "" };
      setSaved(next);
      setDraft(next);
      setStatus({ ok: true, text: "Saved" });
    } catch (err) {
      setStatus({ ok: false, text: err instanceof Error ? err.message : String(err) });
    } finally {
      setBusy(false);
    }
  };
  const number = (
    key: "max_output_tokens" | "max_steps_per_turn",
    min: number,
    max?: number,
  ) => (
    <input
      type="number"
      className="input-line"
      min={min}
      max={max}
      step={max ? 10 : 256}
      value={draft[key]}
      onChange={(e) => set({ [key]: Number(e.target.value) })}
    />
  );
  const line = (key: "profile_name" | "profile_call" | "profile_work", maxLength: number, placeholder = "") => (
    <input
      type="text"
      className="input-line"
      maxLength={maxLength}
      autoComplete="off"
      placeholder={placeholder}
      value={draft[key]}
      onChange={(e) => set({ [key]: e.target.value })}
    />
  );
  const tokens = h.settings?.profile_tokens ?? 0;
  const half = Math.floor(draft.soft_token_cap / 2);
  const context = findMatchingModel(h.models, h.activeModelId)?.context_length ?? 0;
  const own = h.projectPrompts?.notes_file ? h.projectPrompts : null;
  const usesNotes = own !== null && !draft.ignored_notes.includes(own.workspace_root);
  const hasKey = !["", "none"].includes(h.settings?.unsloth_api_key_preview ?? "");
  const hasCustomKey = !["", "none"].includes(h.settings?.custom_api_key_preview ?? "");

  const pages: Record<Exclude<SettingsSection, "tools" | "help">, ReactNode> = {
    profile: (
      <>
        <p className="hint">
          The model reads this before each new chat, so keep it short. A change counts from your next
          new chat or session.
        </p>
        <Field label="Full name">{line("profile_name", 100)}</Field>
        <Field label="What should the model call you?">{line("profile_call", 50)}</Field>
        <Field label="What do you do?">{line("profile_work", 200, "For example: student")}</Field>
        <Field
          label="How do you like your answers, and what should the model know about you?"
          hint={`${draft.chat_instructions.length} of 2,000 characters`}
        >
          <textarea
            className="input-line"
            rows={5}
            maxLength={2000}
            placeholder="For example: Answer in simple English. I study computer science."
            value={draft.chat_instructions}
            onChange={(e) => set({ chat_instructions: e.target.value })}
          />
        </Field>
        <div className="field-row">
          <span className="grow" id="profile-in-code">
            Also in Code mode
          </span>
          <button
            type="button"
            role="switch"
            aria-checked={draft.profile_in_code}
            aria-labelledby="profile-in-code"
            className={`switch ${draft.profile_in_code ? "on" : ""}`}
            onClick={() => set({ profile_in_code: !draft.profile_in_code })}
          />
        </div>
        <p className="hint">
          {tokens ? `Your saved profile adds about ${tokens} tokens to every new chat.` : "An empty profile adds no tokens."}{" "}
          It stays on this computer and is only sent to the model server you have chosen.
        </p>
      </>
    ),
    general: (
      <>
        <Field label="Longest answer, in tokens" hint="One token is about three quarters of a word.">
          {number("max_output_tokens", 256)}
        </Field>
        <Field
          label="Most steps for one message"
          hint="In each step the model reads, changes or runs something. From 10 to 500."
        >
          {number("max_steps_per_turn", 10, 500)}
        </Field>
        {(
          [
            ["second_look", "Look over finished tasks again (long jobs)"],
            ["test_after_answer", "Run the project's tests after an answer that changed files"],
          ] as const
        ).map(([key, label]) => (
          <div className="field-row" key={key}>
            <span className="grow" id={key}>
              {label}
            </span>
            <button
              type="button"
              role="switch"
              aria-checked={draft[key]}
              aria-labelledby={key}
              className={`switch ${draft[key] ? "on" : ""}`}
              onClick={() => set({ [key]: !draft[key] })}
            />
          </div>
        ))}
        <UpdateSettings
          updates={updates}
          daily={draft.check_app_updates}
          onDaily={(on) => set({ check_app_updates: on })}
        />
      </>
    ),
    servers: (
      <>
        <Field label="Get models from" hint={h.modelsError ?? `${h.models.length} models found`}>
          <select
            className="input-line"
            value={h.provider}
            onChange={(e) => {
              setReport(null);
              void h.changeProvider(e.target.value as ProviderType);
            }}
          >
            {PROVIDERS.map(([id, label]) => (
              <option key={id} value={id}>
                {label}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Start new conversations with">
          <select
            className="input-line"
            value={draft.default_provider}
            onChange={(e) => set({ default_provider: e.target.value as ProviderType })}
          >
            {PROVIDERS.map(([id, label]) => (
              <option key={id} value={id}>
                {label}
              </option>
            ))}
          </select>
        </Field>
        <Field label="LM Studio address">
          <input
            type="url"
            className="input-line mono"
            value={draft.lmstudio_url}
            onChange={(e) => set({ lmstudio_url: e.target.value })}
          />
        </Field>
        <Field label="Unsloth Studio address">
          <input
            type="url"
            className="input-line mono"
            value={draft.unsloth_url}
            onChange={(e) => set({ unsloth_url: e.target.value })}
          />
        </Field>
        <Field
          label="Unsloth Studio key"
          hint={
            hasKey
              ? `Saved key: ${h.settings?.unsloth_api_key_preview}`
              : "In Unsloth Studio, open Settings, then API, and copy the key."
          }
        >
          <input
            type="password"
            autoComplete="off"
            className="input-line mono"
            placeholder={hasKey ? "Paste a new key to replace it" : "sk-unsloth-…"}
            value={draft.unsloth_api_key}
            onChange={(e) => set({ unsloth_api_key: e.target.value })}
          />
        </Field>
        <Field
          label="Your own server"
          hint="Any address that speaks OpenAI's language: your own llama-server, vLLM, Ollama and others."
        >
          <input
            type="url"
            className="input-line mono"
            value={draft.custom_url}
            onChange={(e) => set({ custom_url: e.target.value })}
          />
        </Field>
        <Field
          label="Key for your own server"
          hint={hasCustomKey ? `Saved key: ${h.settings?.custom_api_key_preview}` : "Leave empty if it needs none."}
        >
          <input
            type="password"
            autoComplete="off"
            className="input-line mono"
            placeholder={hasCustomKey ? "Paste a new key to replace it" : ""}
            value={draft.custom_api_key}
            onChange={(e) => set({ custom_api_key: e.target.value })}
          />
        </Field>
        <div className="field">
          <div>
            <button
              type="button"
              className="btn"
              disabled={!h.activeModelId}
              onClick={() => {
                h.client
                  ?.preflight(h.provider, h.activeModelId)
                  .then(setReport)
                  .catch((err: unknown) =>
                    setStatus({ ok: false, text: err instanceof Error ? err.message : String(err) }),
                  );
              }}
            >
              Check the current model
            </button>
          </div>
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
    ),
    project: (
      <>
        <p className="hint">
          For <strong>{workspaceDisplayName(h.project)}</strong> only. Code mode adds these to the
          prompt, so short texts keep answers fast.
        </p>
        <Field label="About this project" hint="Saved as .harness/PROJECT_BRIEF.md">
          <textarea
            className="input-line"
            rows={4}
            placeholder="For example: A shop website with a FastAPI server and a React page."
            value={prompts.project_brief}
            onChange={(e) => {
              setPrompts({ ...prompts, project_brief: e.target.value });
              setStatus(null);
            }}
          />
        </Field>
        <Field label="Rules the model must follow" hint="Saved as .harness/PROJECT_RULES.md">
          <textarea
            className="input-line"
            rows={5}
            placeholder="For example: Run the tests after every change. Never touch the migrations folder."
            value={prompts.project_rules}
            onChange={(e) => {
              setPrompts({ ...prompts, project_rules: e.target.value });
              setStatus(null);
            }}
          />
        </Field>
        {own && (
          <div className="field">
            <div className="field-row">
              <strong>The project's own {own.notes_file}</strong>
              <span className="grow" />
              <button
                type="button"
                role="switch"
                aria-checked={usesNotes}
                aria-label={`Let the model read ${own.notes_file}`}
                className={`switch ${usesNotes ? "on" : ""}`}
                onClick={() => {
                  const others = draft.ignored_notes.filter((path) => path !== own.workspace_root);
                  set({ ignored_notes: usesNotes ? [...others, own.workspace_root] : others });
                }}
              />
            </div>
            <small>
              {usesNotes
                ? `Every new session starts with this, about ${own.notes_tokens} tokens.`
                : "The model does not get this."}
              {usesNotes && own.notes_shortened && " The file is longer. The model reads the rest when it needs it."}
              {" It informs the model, but cannot change what the model may do."}
            </small>
            <pre className="text-box">{own.notes}</pre>
          </div>
        )}
      </>
    ),
    length: (
      <>
        <p className="hint">
          Your model reads the whole conversation again for every answer. Archiving older messages
          keeps it fast. They stay searchable.
        </p>
        <Field label="When a chat gets long">
          <select
            className="input-line"
            value={draft.rollover_mode}
            onChange={(e) => set({ rollover_mode: e.target.value as RolloverMode })}
          >
            <option value="auto">Archive older messages by itself</option>
            <option value="ask">Remind me first</option>
            <option value="off">Do nothing</option>
          </select>
        </Field>
        <div className="load-rows narrow">
          <SliderSetting
            label="Long means more than, in tokens"
            value={draft.soft_token_cap}
            knob={draft.soft_token_cap}
            min={2_000}
            max={MOST}
            scale={doubling(2_000, Math.max(SLIDER_END, draft.soft_token_cap), 500)}
            unit=" tokens"
            text="Smaller makes answers start sooner. Larger lets the model remember more by itself."
            row={{
              setting: "soft_token_cap",
              changed: draft.soft_token_cap !== LONG_CHAT.soft_token_cap,
              onReset: () => set(LONG_CHAT),
            }}
            onChange={(size) => {
              if (size === null) return;
              // What is left has to be clearly shorter than what is long
              set({ soft_token_cap: size, rollover_floor_tokens: Math.min(draft.rollover_floor_tokens, Math.floor(size / 2)) });
            }}
          />
          <SliderSetting
            label="Shorten it to about, in tokens"
            value={draft.rollover_floor_tokens}
            knob={draft.rollover_floor_tokens}
            min={500}
            max={Math.max(half, draft.rollover_floor_tokens)}
            scale={doubling(500, Math.max(half, draft.rollover_floor_tokens), 100)}
            unit=" tokens"
            row={{
              setting: "rollover_floor_tokens",
              changed: draft.rollover_floor_tokens !== LONG_CHAT.rollover_floor_tokens,
              onReset: () => set({ rollover_floor_tokens: Math.min(LONG_CHAT.rollover_floor_tokens, half) }),
            }}
            onChange={(size) => size !== null && set({ rollover_floor_tokens: size })}
          />
        </div>
        {context > 0 && context * 0.75 < draft.soft_token_cap && (
          <p className="hint">
            Your model has a context of {context.toLocaleString("en-US")} tokens. Its chats are shortened at{" "}
            {Math.floor(context * 0.75).toLocaleString("en-US")}, so that there is room for the answer.
          </p>
        )}
        <ReadChatsSettings
          client={h.client}
          on={draft.keep_read_chats}
          gb={draft.keep_read_chats_gb}
          saved={`${saved.keep_read_chats} ${saved.keep_read_chats_gb}`}
          onChange={set}
          onEnginePage={onEnginePage}
        />
      </>
    ),
    permissions: (
      <>
        <Field
          label="What the model may do in new sessions"
          hint={`${PERMISSIONS.find((p) => p.id === draft.terminal_mode)?.hint} ${ALWAYS_SAFE}`}
        >
          <select
            className="input-line"
            value={draft.terminal_mode}
            onChange={(e) => set({ terminal_mode: e.target.value as TerminalMode })}
          >
            {PERMISSIONS.map((p) => (
              <option key={p.id} value={p.id}>
                {p.label}
              </option>
            ))}
          </select>
        </Field>
        <div className="field">
          <strong>Always allowed</strong>
          {h.rules.length === 0 && (
            <small>Nothing yet. "Always allow" in a question adds it here.</small>
          )}
          <ul className="plain-list">
            {h.rules.map((rule) => (
              <li key={rule.id} className="list-row">
                <span className="tag">{ACTION_WORDS[rule.action] ?? rule.action}</span>
                <span className="list-row-text mono" title={rule.workspace_root}>
                  {rule.pattern}
                </span>
                <button
                  type="button"
                  className="ghost-btn"
                  aria-label={`Stop allowing ${rule.pattern}`}
                  title="Ask again next time"
                  onClick={() => void h.revokeRule(rule.id)}
                >
                  <Trash2 size={14} />
                </button>
              </li>
            ))}
          </ul>
        </div>
      </>
    ),
  };

  return (
    <Dialog title="Settings" size="large" onClose={onClose}>
      <div className="settings">
        <nav className="settings-nav" role="tablist" aria-label="Settings">
          {SECTIONS.map(([id, label]) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={section === id}
              onClick={() => setSection(id)}
            >
              {label}
            </button>
          ))}
        </nav>
        {section === "tools" || section === "help" ? (
          // Every change here counts at once, so there is nothing to save
          <div className="settings-page" role="tabpanel">
            <div className="settings-fields">
              {section === "help" ? (
                <ReportProblem client={h.client} />
              ) : (
                h.client && <McpPage client={h.client} onRulesChanged={() => void h.refreshRules()} />
              )}
            </div>
          </div>
        ) : (
          <form
            className="settings-page"
            role="tabpanel"
            onSubmit={(e) => {
              e.preventDefault();
              void save();
            }}
          >
            <div className="settings-fields">{pages[section]}</div>
            <footer className="dialog-foot">
              {status && (
                <span role="status" className={status.ok ? "ok-text" : "error-text"}>
                  {status.text}
                </span>
              )}
              <span className="grow" />
              <button
                type="submit"
                className="btn primary"
                disabled={busy || (!settingsChanged && !promptsChanged)}
              >
                {busy ? "Saving" : "Save"}
              </button>
            </footer>
          </form>
        )}
      </div>
    </Dialog>
  );
}
