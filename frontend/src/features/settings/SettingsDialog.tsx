import { type ReactNode, useEffect, useRef, useState } from "react";
import {
  Brain,
  Folder,
  LifeBuoy,
  Mic,
  Palette,
  Plug,
  ScrollText,
  Server,
  ShieldCheck,
  SlidersHorizontal,
  UserRound,
  Users,
} from "lucide-react";
import type { ProviderType, UpdateSettingsRequest } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import type { Harness } from "../../state/useHarness";
import { withNewer } from "../../utils/typedOn";
import { ReportProblem } from "../help/ReportProblem";
import { McpPage } from "../mcp/McpPage";
import type { AppUpdates } from "../updates/useAppUpdate";
import { AgentsPage } from "./AgentsPage";
import { DesignPage } from "./DesignPage";
import { type Draft, editable } from "./draft";
import { GeneralPage } from "./GeneralPage";
import { LengthPage } from "./LengthPage";
import { MemoryPage } from "./MemoryPage";
import { PermissionsPage } from "./PermissionsPage";
import { ProfilePage } from "./ProfilePage";
import { ProjectPage, type Prompts } from "./ProjectPage";
import { ServersPage } from "./ServersPage";
import { VoicePage } from "./VoicePage";

export type SettingsSection =
  | "profile" | "design" | "general" | "memory" | "voice" | "servers" | "tools" | "project" | "length" | "permissions" | "agents" | "help";

const SECTIONS: [SettingsSection, string, typeof Palette][] = [
  ["profile", "Profile", UserRound],
  ["design", "Design", Palette],
  ["general", "General", SlidersHorizontal],
  ["memory", "Memory", Brain],
  ["voice", "Voice", Mic],
  ["servers", "Model source", Server],
  ["tools", "Extra tools (MCP)", Plug],
  ["project", "This project", Folder],
  ["length", "Long chats", ScrollText],
  ["permissions", "Permissions", ShieldCheck],
  ["agents", "Multi-Agent Mode", Users],
  ["help", "Help", LifeBuoy],
];

export function SettingsDialog({
  h,
  updates,
  section: first,
  withKey,
  onClose,
  onEnginePage,
  onVoiceModels,
  onModelContext,
}: {
  h: Harness;
  updates: AppUpdates;
  section: SettingsSection;
  /** Model source shows the cloud services at once, for somebody who came to enter a key */
  withKey?: boolean;
  onClose: () => void;
  onEnginePage: () => void;
  onVoiceModels: () => void;
  /** Opens the window that sets how much the model can hold */
  onModelContext?: () => void;
}) {
  const [section, setSection] = useState(first);
  const [saved, setSaved] = useState<Draft | null>(h.settings && editable(h.settings));
  const [draft, setDraft] = useState<Draft | null>(saved);
  const savedPrompts = {
    project_rules: h.projectPrompts?.project_rules ?? "",
    project_brief: h.projectPrompts?.project_brief ?? "",
  };
  const [prompts, setPrompts] = useState(savedPrompts);
  const sentPrompts = useRef<Prompts | null>(null); // while they are being saved
  const [status, setStatus] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [looking, setLooking] = useState(false);
  // The radio moves at once, not only when the choice has been saved
  const [picked, setPicked] = useState<ProviderType | null>(null);

  useEffect(() => {
    const sent = sentPrompts.current;
    sentPrompts.current = null;
    setPrompts((now) => (sent ? withNewer(savedPrompts, sent, now) : savedPrompts));
  }, [h.projectPrompts]);
  useEffect(() => {
    if (!status?.ok) return;
    const timer = setTimeout(() => setStatus(null), 2000);
    return () => clearTimeout(timer);
  }, [status]);
  if (!draft || !saved) return null;

  const set = (patch: Partial<Draft>) => {
    setDraft((now) => now && { ...now, ...patch });
    setStatus(null);
  };
  const changed = Object.fromEntries(
    Object.entries(draft).filter(([key, value]) => value !== saved[key as keyof Draft]),
  ) as UpdateSettingsRequest;
  const settingsChanged = Object.keys(changed).length > 0;
  const promptsChanged =
    prompts.project_rules !== savedPrompts.project_rules ||
    prompts.project_brief !== savedPrompts.project_brief;
  const unsaved = settingsChanged || promptsChanged;
  const fail = (err: unknown) => setStatus({ ok: false, text: err instanceof Error ? err.message : String(err) });
  const look = async (search: () => Promise<void>) => {
    setLooking(true);
    try {
      await search();
    } catch (err) {
      fail(err);
    } finally {
      setLooking(false);
    }
  };
  // Saving a new default also moves the open conversation to it
  const choose = (id: ProviderType) => {
    setPicked(id);
    void look(() =>
      id === h.settings?.default_provider ? h.changeProvider(id) : h.saveSettings({ default_provider: id }),
    ).finally(() => setPicked(null));
  };

  const save = async () => {
    setBusy(true);
    try {
      if (promptsChanged) {
        sentPrompts.current = prompts;
        await h.savePrompts(prompts);
      }
      if (settingsChanged) await h.saveSettings(changed);
      const next = { ...draft, unsloth_api_key: "", custom_api_key: "" };
      setSaved(next);
      setDraft((now) => now && withNewer(next, draft, now));
      setStatus({ ok: true, text: "Saved" });
      if (Object.keys(changed).some((key) => /_url$|_api_key$/.test(key))) void look(h.refreshModels);
    } catch (err) {
      fail(err);
    } finally {
      setBusy(false);
    }
  };
  const discard = () => {
    setDraft(saved);
    setPrompts(savedPrompts);
    setStatus(null);
  };

  const page = { draft, set };
  const pages: Record<Exclude<SettingsSection, "design" | "tools" | "agents" | "help">, ReactNode> = {
    profile: <ProfilePage {...page} tokens={h.settings?.profile_tokens ?? 0} />,
    general: <GeneralPage {...page} updates={updates} />,
    memory: <MemoryPage {...page} h={h} />,
    voice: <VoicePage {...page} h={h} onModels={onVoiceModels} />,
    servers: (
      <ServersPage {...page} h={h} source={picked ?? h.provider} looking={looking} choose={choose} onError={fail} onEnginePage={onEnginePage} withKey={withKey} />
    ),
    project: (
      <ProjectPage
        {...page}
        h={h}
        prompts={prompts}
        onPrompts={(next) => {
          setPrompts(next);
          setStatus(null);
        }}
      />
    ),
    length: <LengthPage {...page} h={h} saved={saved} onEnginePage={onEnginePage} onModelContext={onModelContext} />,
    permissions: <PermissionsPage {...page} h={h} />,
  };

  return (
    <Dialog title="Settings" size="large" onClose={onClose}>
      <div className="settings">
        <nav className="settings-nav" role="tablist" aria-label="Settings">
          {SECTIONS.map(([id, label, Icon]) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={section === id}
              onClick={() => setSection(id)}
            >
              <Icon size={16} strokeWidth={1.8} />
              {label}
            </button>
          ))}
        </nav>
        {section === "design" || section === "tools" || section === "agents" || section === "help" ? (
          // Every change here counts at once, so there is nothing to save
          <div className="settings-page" role="tabpanel">
            <div className={`settings-fields ${section === "design" ? "rows" : ""}`}>
              {section === "design" ? (
                <DesignPage />
              ) : section === "help" ? (
                <ReportProblem client={h.client} />
              ) : section === "agents" ? (
                h.client && <AgentsPage client={h.client} />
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
            <div className="settings-fields rows">{pages[section]}</div>
            {(unsaved || status) && (
              <footer className="dialog-foot">
                <span role="status" className={status ? (status.ok ? "ok-text" : "error-text") : "muted"}>
                  {status?.text ?? "Not saved yet"}
                </span>
                <span className="grow" />
                {unsaved && (
                  <>
                    <button type="button" className="btn plain" disabled={busy} onClick={discard}>
                      Discard
                    </button>
                    <button type="submit" className="btn primary" disabled={busy}>
                      {busy ? "Saving" : "Save"}
                    </button>
                  </>
                )}
              </footer>
            )}
          </form>
        )}
      </div>
    </Dialog>
  );
}
