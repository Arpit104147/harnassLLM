import { type ReactNode, useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, Folder, FolderOpen, FolderPlus, Layers, PanelLeft, Plus, Search, Settings, X } from "lucide-react";
import type { ChatSearchHit, SessionInfo } from "../../api/client";
import type { ChatSpace } from "../../api/v049";
import type { AppMode } from "../../state/useHarness";
import { dayGroup } from "../../utils/describe";
import { normalizeWorkspacePath, sameWorkspace, workspaceDisplayName } from "../../utils/workspace";
import { Rail, type RailProps } from "./Rail";
import { DeleteButton, type LiveStatus, SessionRow } from "./SessionRow";

export type Screen = AppMode | "models" | "editor";

/** In a browser, Ctrl+N opens a new window */
const IN_THE_APP = "__TAURI_INTERNALS__" in window;

/** What the list beside the bar is about */
const TITLES: Record<Screen, string> = {
  chat: "Chats",
  research: "Research",
  code: "Projects",
  models: "Models",
  editor: "Files",
};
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

export interface SidebarProps extends RailProps {
  mode: AppMode;
  /** Whether the list is shown. The bar with the screens always is */
  open?: boolean;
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

/** Code sessions under the project they belong to. The project that is worked in is marked. */
function ProjectList({
  projects,
  project,
  sessions,
  starting,
  query,
  row,
  onNew,
  onOpenProject,
  onDeleteProject,
}: {
  projects: string[];
  project: string;
  sessions: SessionInfo[];
  /** A new session is open that is not in the list yet, because nothing was sent */
  starting: boolean;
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
  const show = (path: string) => setClosed((prev) => (prev[path] ? { ...prev, [path]: false } : prev));
  // Whoever goes to a project wants to see it, also when it was closed before
  useEffect(() => show(normalizeWorkspacePath(project)), [project]);

  return (
    <>
      {all.map((path) => {
        const name = workspaceDisplayName(path);
        const mine = sessions.filter((s) => sameWorkspace(s.workspace_root, path));
        const shown = q && !name.toLowerCase().includes(q)
          ? mine.filter((s) => s.title.toLowerCase().includes(q))
          : mine;
        if (q && shown.length === 0 && !name.toLowerCase().includes(q)) return null;
        const here = sameWorkspace(path, project);
        const empty = mine.length === 0 && !(here && starting); // nothing to open or close
        const open = !empty && (q ? true : !closed[path]);
        return (
          <section key={path} aria-label={`Project ${name}`}>
            <div className={`project-row ${here ? "here" : ""} ${here && !open ? "active" : ""}`}>
              <button
                type="button"
                className="project-open"
                aria-expanded={empty ? undefined : open}
                aria-current={here ? "true" : undefined}
                title={here ? `${path}\nYou are working in this project` : path}
                onClick={() => (empty ? onNew(path) : setClosed((prev) => ({ ...prev, [path]: !prev[path] })))}
              >
                {open ? <ChevronDown size={13} /> : <ChevronRight size={13} className={empty ? "empty" : undefined} />}
                {open ? <FolderOpen size={15} /> : <Folder size={15} />}
                <span>{name}</span>
              </button>
              <button
                type="button"
                className="row-action"
                aria-label={`New session in ${name}`}
                title={`New session in ${name}`}
                onClick={() => {
                  show(path);
                  onNew(path);
                }}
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
            {open && here && starting && !q && (
              <div className="session-row active" aria-current="page">
                <span className="session-open">
                  <span className="session-title">New session</span>
                </span>
              </div>
            )}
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

  const rail = <Rail {...props} />;
  if (props.open === false) return rail;
  return (
    <>
      {rail}
      <aside className="sidebar" aria-label="Sidebar">
        <div className="list-head">
          <h2>{TITLES[props.screen]}</h2>
          <button
            type="button"
            className="ghost-btn"
            aria-label="Hide the sidebar"
            title="Hide the sidebar (Ctrl+B)"
            onClick={props.onHide}
          >
            <PanelLeft size={17} />
          </button>
        </div>
        {props.screen === "models" ? (
          props.modelsNav
        ) : props.screen === "editor" ? (
          props.editorNav
        ) : (
          <>
            <button type="button" className="btn primary new-button" onClick={() => props.onNew()}>
              <Plus size={17} strokeWidth={2.2} />
              {WORDS[mode].start}
              {IN_THE_APP && <kbd aria-hidden="true">Ctrl N</kbd>}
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
                  starting={!props.activeSessionId}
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
      </aside>
    </>
  );
}
