import { type ReactNode, useEffect, useMemo, useState } from "react";
import {
  BookOpen,
  Boxes,
  ChevronDown,
  ChevronRight,
  Code2,
  FilePen,
  Folder,
  FolderPlus,
  Layers,
  MessageCircle,
  Microscope,
  Moon,
  PanelLeft,
  Plus,
  Search,
  Settings,
  Sparkles,
  Sun,
  X,
} from "lucide-react";
import type { ChatSearchHit, SessionInfo } from "../../api/client";
import type { ChatSpace } from "../../api/v049";
import type { AppMode } from "../../state/useHarness";
import { useVisualEffects } from "../../utils/appearance";
import { dayGroup } from "../../utils/describe";
import { normalizeWorkspacePath, sameWorkspace, workspaceDisplayName } from "../../utils/workspace";
import { DeleteButton, type LiveStatus, SessionRow } from "./SessionRow";

export type Screen = AppMode | "models" | "editor";

/** The three ways of working in one row, the other screens below them */
const SCREENS: [Screen, string, typeof Code2][][] = [
  [
    ["chat", "Chat", MessageCircle],
    ["research", "Research", Microscope],
    ["code", "Code", Code2],
  ],
  [
    ["models", "Models", Boxes],
    ["editor", "Editor", FilePen],
  ],
];
const WORDS: Record<AppMode, { start: string; search: string; list: string; empty: string }> = {
  chat: { start: "New chat", search: "Search chats", list: "Chats", empty: "Your chats will appear here." },
  research: {
    start: "New research",
    search: "Search research",
    list: "Researches",
    empty: "Your research will appear here.",
  },
  code: { start: "New session", search: "Search sessions", list: "Projects", empty: "" },
};

export interface SidebarProps {
  mode: AppMode;
  screen: Screen;
  onChangeScreen: (screen: Screen) => void;
  /** Takes the place of the conversations on the Models screen */
  modelsNav: ReactNode;
  /** Takes their place in the editor */
  editorNav?: ReactNode;
  sessions: SessionInfo[];
  activeSessionId: string | null;
  liveStatus: Record<string, LiveStatus>;
  /** By session, how far its long job came, such as "2 of 8" */
  jobProgress: Record<string, string>;
  projects: string[];
  project: string;
  engineCard: ReactNode;
  /** Says that there is a newer version of the app */
  updateNotice?: ReactNode;
  theme: "light" | "dark";
  onSearch: (query: string) => Promise<ChatSearchHit[]>;
  onOpen: (session: SessionInfo) => void;
  onNew: (project?: string) => void;
  /** Another name, or a pin */
  onLabel: (id: string, patch: { title?: string; pinned?: boolean }) => void;
  onDelete: (id: string) => Promise<void> | void;
  onOpenProject: () => void;
  onDeleteProject: (path: string) => Promise<void> | void;
  spaces?: ChatSpace[];
  activeSpaceId?: string;
  onNewSpace?: () => void;
  onOpenSpace?: (space: ChatSpace) => void;
  onNewChatInSpace?: (spaceId: string) => void;
  skillsOpen: boolean;
  onOpenSkills: () => void;
  onOpenSettings: () => void;
  /** Set when the user gave a name */
  user: { full: string; initials: string } | null;
  onOpenProfile: () => void;
  onToggleTheme: () => void;
  onHide: () => void;
}

/** Pinned chats, then the others by day, newest first. A search also looks inside the messages. */
function ChatList({
  chats,
  query,
  hits,
  empty,
  row,
}: {
  empty: string;
  chats: SessionInfo[];
  query: string;
  hits: ChatSearchHit[];
  row: (session: SessionInfo, snippet?: string) => ReactNode;
}) {
  if (query) {
    const snippets = new Map(hits.map((h) => [h.session_id, h.snippet]));
    const found = chats.filter(
      (c) => snippets.has(c.id) || c.title.toLowerCase().includes(query.toLowerCase()),
    );
    return found.length > 0 ? (
      <>{found.map((c) => row(c, snippets.get(c.id)))}</>
    ) : (
      <p className="list-empty">Nothing found.</p>
    );
  }
  const now = new Date();
  const groups = new Map<string, SessionInfo[]>();
  for (const chat of chats) {
    const day = chat.pinned ? "Pinned" : dayGroup(chat.updated_at ?? chat.created_at ?? "", now);
    groups.set(day, [...(groups.get(day) ?? []), chat]);
  }
  if (groups.size === 0) return <p className="list-empty">{empty}</p>;
  return (
    <>
      {[...groups].map(([day, list]) => (
        <section key={day} aria-label={day}>
          <h2 className="list-label">{day}</h2>
          {list.map((c) => row(c))}
        </section>
      ))}
    </>
  );
}

/** Code sessions under the project they belong to. */
function ProjectList({
  projects,
  project,
  sessions,
  query,
  row,
  onNew,
  onOpenProject,
  onDeleteProject,
}: {
  projects: string[];
  project: string;
  sessions: SessionInfo[];
  query: string;
  row: (session: SessionInfo) => ReactNode;
  onNew: (project: string) => void;
  onOpenProject: () => void;
  onDeleteProject: (path: string) => Promise<void> | void;
}) {
  const [closed, setClosed] = useState<Record<string, boolean>>({});
  const q = query.toLowerCase();
  const all = useMemo(() => {
    const paths = [project, ...projects, ...sessions.map((s) => s.workspace_root)]
      .map((p) => normalizeWorkspacePath(p))
      .filter((p) => p && p !== ".");
    return [...new Set(paths)];
  }, [projects, project, sessions]);

  return (
    <>
      {all.map((path) => {
        const name = workspaceDisplayName(path);
        const mine = sessions.filter((s) => sameWorkspace(s.workspace_root, path));
        const shown = q && !name.toLowerCase().includes(q)
          ? mine.filter((s) => s.title.toLowerCase().includes(q))
          : mine;
        if (q && shown.length === 0 && !name.toLowerCase().includes(q)) return null;
        const open = q ? true : !closed[path];
        return (
          <section key={path} aria-label={`Project ${name}`}>
            <div className="project-row">
              <button
                type="button"
                className="project-open"
                aria-expanded={open}
                title={path}
                onClick={() => setClosed((prev) => ({ ...prev, [path]: !prev[path] }))}
              >
                {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                <Folder size={13} />
                <span>{name}</span>
              </button>
              <button
                type="button"
                className="row-action"
                aria-label={`New session in ${name}`}
                title={`New session in ${name}`}
                onClick={() => onNew(path)}
              >
                <Plus size={14} />
              </button>
              {all.length > 1 && (
                <DeleteButton
                  what={`project ${name} from this list`}
                  onDelete={() => onDeleteProject(path)}
                />
              )}
            </div>
            {open && shown.map((s) => row(s))}
          </section>
        );
      })}
      <button type="button" className="list-link" onClick={onOpenProject}>
        <FolderPlus size={14} />
        Open a project
      </button>
    </>
  );
}

export function Sidebar(props: SidebarProps) {
  const { mode, sessions, onSearch } = props;
  const [visualEffects, setVisualEffects] = useVisualEffects();
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<ChatSearchHit[]>([]);
  const trimmed = query.trim();

  useEffect(() => setQuery(""), [mode]);
  useEffect(() => {
    if (mode === "code" || trimmed.length < 2) {
      setHits([]);
      return;
    }
    let current = true;
    const timer = window.setTimeout(() => {
      void onSearch(trimmed)
        .then((found) => current && setHits(found))
        .catch(() => {});
    }, 200);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [mode, trimmed, onSearch]);

  const row = (session: SessionInfo, snippet?: string) => (
    <SessionRow
      key={session.id}
      session={session}
      active={session.id === props.activeSessionId}
      status={props.liveStatus[session.id]}
      progress={props.jobProgress[session.id]}
      snippet={snippet}
      onSelect={() => props.onOpen(session)}
      onLabel={(patch) => props.onLabel(session.id, patch)}
      onDelete={() => props.onDelete(session.id)}
    />
  );
  const mine = sessions
    .filter((s) => (mode === "code" ? !s.chat_only : s.chat_only && Boolean(s.research) === (mode === "research")))
    .sort((a, b) => Number(b.pinned) - Number(a.pinned));

  return (
    <aside className="sidebar" aria-label="Sidebar">
      <div className="brand">
        <img className="brand-mark" src="/icon.svg" alt="" />
        harnassLLM
        <span className="grow" />
        <button
          type="button"
          className="ghost-btn"
          aria-label="Hide the sidebar"
          title="Hide the sidebar"
          onClick={props.onHide}
        >
          <PanelLeft size={16} />
        </button>
      </div>
      <div
        className="mode-switch mode-rows"
        role="tablist"
        aria-label="Mode"
        onKeyDown={(e) => {
          if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
          const flat = SCREENS.flat();
          const idx = flat.findIndex(([v]) => v === props.screen);
          if (idx < 0) return;
          e.preventDefault();
          const nextIdx = (idx + (e.key === "ArrowRight" ? 1 : -1) + flat.length) % flat.length;
          props.onChangeScreen(flat[nextIdx][0]);
          const tabs = e.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]');
          tabs[nextIdx]?.focus();
        }}
      >
        {SCREENS.map((screens, row) => (
          <div key={row} role="presentation">
            {screens.map(([value, label, Icon]) => (
              <button
                key={value}
                type="button"
                role="tab"
                aria-selected={props.screen === value}
                onClick={() => props.onChangeScreen(value)}
              >
                <Icon size={13} />
                {label}
              </button>
            ))}
          </div>
        ))}
      </div>
      {props.screen === "models" ? (
        props.modelsNav
      ) : props.screen === "editor" ? (
        props.editorNav
      ) : (
        <>
          <button type="button" className="btn new-button" onClick={() => props.onNew()}>
            <Plus size={15} />
            {WORDS[mode].start}
          </button>
          <label className="search-box">
            <Search size={14} />
            <input
              type="search"
              placeholder={WORDS[mode].search}
              aria-label={WORDS[mode].search}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            {query && (
              <button type="button" aria-label="Clear search" onClick={() => setQuery("")}>
                <X size={13} />
              </button>
            )}
          </label>
          <nav className="session-list" aria-label={WORDS[mode].list}>
            {mode !== "code" ? (
              <>
                {mode === "chat" && props.onNewSpace && (
                  <section className="spaces-section" aria-label="Spaces">
                    <div className="spaces-head">
                      <h2 className="list-label spaces-heading">Spaces</h2>
                      <button
                        type="button"
                        className="space-add-btn"
                        aria-label="New space"
                        title="Create a shared-document Space"
                        onClick={props.onNewSpace}
                      >
                        <Plus size={14} />
                      </button>
                    </div>
                    {(props.spaces ?? []).length === 0 ? (
                      <button
                        type="button"
                        className="list-link space-empty-btn"
                        onClick={props.onNewSpace}
                        title="Group chats around shared PDFs, Excel sheets, and instructions"
                      >
                        <Layers size={14} />
                        <span>New space</span>
                      </button>
                    ) : (
                      <div className="spaces-list">
                        {(props.spaces ?? []).map((sp) => (
                          <div
                            key={sp.id}
                            className={`space-row ${props.activeSpaceId === sp.id ? "active" : ""}`}
                          >
                            <button
                              type="button"
                              className="space-open"
                              onClick={() => props.onOpenSpace?.(sp)}
                              title={sp.description || `Open ${sp.name}`}
                            >
                              <Layers size={13} className="space-row-icon" />
                              <span className="space-row-name">{sp.name}</span>
                              {sp.doc_count > 0 && (
                                <span className="space-row-count" title={`${sp.doc_count} shared file${sp.doc_count === 1 ? "" : "s"}`}>
                                  {sp.doc_count}
                                </span>
                              )}
                            </button>
                            <button
                              type="button"
                              className="space-row-act"
                              aria-label={`Manage ${sp.name}`}
                              title="Edit Space & shared files"
                              onClick={() => props.onOpenSpace?.(sp)}
                            >
                              <Settings size={12} />
                            </button>
                            <button
                              type="button"
                              className="space-row-act"
                              aria-label={`New chat in ${sp.name}`}
                              title={`New chat in ${sp.name}`}
                              onClick={() => props.onNewChatInSpace?.(sp.id)}
                            >
                              <Plus size={13} />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </section>
                )}
                <ChatList chats={mine} query={trimmed} hits={hits} empty={WORDS[mode].empty} row={row} />
              </>
            ) : (
              <ProjectList
                projects={props.projects}
                project={props.project}
                sessions={mine}
                query={trimmed}
                row={row}
                onNew={(path) => props.onNew(path)}
                onOpenProject={props.onOpenProject}
                onDeleteProject={props.onDeleteProject}
              />
            )}
          </nav>
        </>
      )}
      {props.updateNotice}
      {props.screen === "editor" ? null : props.engineCard}
      <div className="sidebar-foot">
        <button
          type="button"
          className="btn plain"
          aria-current={props.skillsOpen ? "page" : undefined}
          onClick={props.onOpenSkills}
        >
          <BookOpen size={15} />
          Skills
        </button>
        <button type="button" className="btn plain" onClick={props.onOpenSettings}>
          <Settings size={15} />
          Settings
        </button>
        <button
          type="button"
          className={`btn plain visual-fx-toggle ${visualEffects ? "on" : "off"}`}
          aria-pressed={visualEffects}
          aria-label={visualEffects ? "Disable visual effects" : "Enable visual effects"}
          title={
            visualEffects
              ? "Visual effects on (blur, animations, dashboard cards) — click to disable"
              : "Visual effects off — click to enable"
          }
          onClick={() => setVisualEffects(!visualEffects)}
        >
          <Sparkles size={15} />
        </button>
        <button
          type="button"
          className="btn plain"
          aria-label={`Switch to ${props.theme === "light" ? "dark" : "light"} theme`}
          title={`Switch to ${props.theme === "light" ? "dark" : "light"} theme`}
          onClick={props.onToggleTheme}
        >
          {props.theme === "light" ? <Moon size={15} /> : <Sun size={15} />}
        </button>
      </div>
      {props.user && (
        <button type="button" className="btn plain sidebar-user" title="Open your profile" onClick={props.onOpenProfile}>
          <span className="initials" aria-hidden="true">
            {props.user.initials}
          </span>
          <span className="name">{props.user.full}</span>
        </button>
      )}
    </aside>
  );
}
