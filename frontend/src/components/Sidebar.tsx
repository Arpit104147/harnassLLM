import { useEffect, useMemo, useState } from "react";
import {
  BookOpen,
  Check,
  ChevronDown,
  ChevronRight,
  Folder,
  FolderCog,
  MessageSquare,
  Moon,
  Plus,
  Search,
  Settings,
  Sun,
  Trash2,
  X,
} from "lucide-react";
import type { SessionInfo } from "../api/client";
import {
  normalizeWorkspacePath,
  sameWorkspace,
  workspaceDisplayName,
} from "../utils/workspace";

/** What a chat is doing while its answer is in progress */
export type LiveStatus = "running" | "approval";

const LIVE_STATUS_LABELS: Record<LiveStatus, string> = {
  running: "Answering",
  approval: "Waiting for your approval",
};

interface SidebarProps {
  workspaces: string[];
  workspaceRoot: string;
  onSelectWorkspace: (ws: string) => void;
  onDeleteWorkspace?: (ws: string) => Promise<void> | void;
  sessions: SessionInfo[];
  activeSessionId: string | null;
  liveStatus?: Record<string, LiveStatus>;
  onSelectSession: (s: SessionInfo) => void;
  onNewSession: (ws?: string) => void;
  onDeleteSession: (sessionId: string) => Promise<void> | void;
  onOpenWorkspaceSettings: () => void;
  onOpenSkills: () => void;
  onOpenSettings: () => void;
  theme: "light" | "dark";
  onToggleTheme: () => void;
}

export function Sidebar({
  workspaces,
  workspaceRoot,
  onSelectWorkspace,
  onDeleteWorkspace,
  sessions,
  activeSessionId,
  liveStatus = {},
  onSelectSession,
  onNewSession,
  onDeleteSession,
  onOpenWorkspaceSettings,
  onOpenSkills,
  onOpenSettings,
  theme,
  onToggleTheme,
}: SidebarProps) {
  const [search, setSearch] = useState("");
  const [collapsedWorkspaces, setCollapsedWorkspaces] = useState<Record<string, boolean>>({});
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [confirmDeleteWs, setConfirmDeleteWs] = useState<string | null>(null);
  const [deletingWs, setDeletingWs] = useState<string | null>(null);

  // Ensure the newly selected workspace always expands smoothly.
  useEffect(() => {
    const key = normalizeWorkspacePath(workspaceRoot);
    if (!key) return;
    setCollapsedWorkspaces((prev) => {
      if (!prev[key]) return prev;
      return { ...prev, [key]: false };
    });
  }, [workspaceRoot]);

  const orderedWorkspaces = useMemo(() => {
    const seen = new Set<string>();
    const list: string[] = [];
    const add = (raw?: string | null) => {
      const norm = normalizeWorkspacePath(raw || "");
      if (!norm || seen.has(norm)) return;
      seen.add(norm);
      list.push(norm);
    };
    add(workspaceRoot);
    for (const w of workspaces) add(w);
    for (const s of sessions) add(s.workspace_root);
    return list;
  }, [workspaces, workspaceRoot, sessions]);

  const groupedWorkspaces = useMemo(() => {
    const q = search.trim().toLowerCase();
    return orderedWorkspaces
      .map((ws) => {
        const allInWs = sessions.filter((s) => sameWorkspace(s.workspace_root, ws));
        const matchingInWs = q
          ? allInWs.filter(
              (s) =>
                s.title.toLowerCase().includes(q) ||
                s.active_model_id.toLowerCase().includes(q),
            )
          : allInWs;
        const wsMatchesQuery =
          !q ||
          workspaceDisplayName(ws).toLowerCase().includes(q) ||
          ws.toLowerCase().includes(q);
        return {
          ws,
          allCount: allInWs.length,
          chats: q && wsMatchesQuery && matchingInWs.length === 0 ? allInWs : matchingInWs,
          visible: !q || wsMatchesQuery || matchingInWs.length > 0,
        };
      })
      .filter((entry) => entry.visible);
  }, [orderedWorkspaces, sessions, search]);

  const toggleCollapse = (wsKey: string) => {
    setCollapsedWorkspaces((prev) => ({
      ...prev,
      [wsKey]: !prev[wsKey],
    }));
  };

  return (
    <aside className="sidebar" aria-label="Workspace and Chats Sidebar">
      <div className="sidebar-head">
        <div className="brand-mark">
          <span className="brand-dot" />
          <span>harnassLLM</span>
        </div>
        <button
          type="button"
          className="icon-btn primary"
          onClick={() => onNewSession(workspaceRoot)}
          title="New chat in active workspace"
        >
          <Plus size={14} />
          New Chat
        </button>
      </div>

      {/* Filter Chats & Workspaces */}
      <div className="sidebar-section" style={{ paddingBottom: 10 }}>
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
          }}
        >
          <span className="section-label">Workspaces &amp; Chats</span>
          <button
            type="button"
            className="icon-btn"
            style={{ padding: "3px 7px", fontSize: 11.5 }}
            onClick={onOpenWorkspaceSettings}
            title="Manage workspace locations &amp; model in Settings"
            aria-label="Manage workspaces"
          >
            <FolderCog size={12} />
            Locations
          </button>
        </div>
        <div className="search-input-wrap">
          <Search size={13} className="search-input-icon" />
          <input
            type="text"
            className="input-line search-input"
            placeholder="Search chats..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            aria-label="Search chats"
          />
          {search && (
            <button
              type="button"
              className="search-clear-btn"
              onClick={() => setSearch("")}
              aria-label="Clear search"
            >
              <X size={12} />
            </button>
          )}
        </div>
      </div>

      {/* Dedicated Workspaces Tree + Per-Workspace Chats */}
      <div className="session-list" role="navigation" aria-label="Workspaces and per-workspace chats">
        {groupedWorkspaces.length === 0 ? (
          <div className="empty-sidebar-note">
            No matching workspaces or chats.
          </div>
        ) : (
          groupedWorkspaces.map(({ ws, chats, allCount }) => {
            const isActiveWs = sameWorkspace(ws, workspaceRoot);
            const isExpanded = search.trim() ? true : !collapsedWorkspaces[ws];
            const wsName = workspaceDisplayName(ws);
            const isConfirmingWs = confirmDeleteWs === ws;
            const isDeletingThisWs = deletingWs === ws;
            const canDeleteWs = Boolean(onDeleteWorkspace && orderedWorkspaces.length > 1);

            return (
              <section
                key={ws}
                className={`ws-group ${isActiveWs ? "active" : ""}`}
                aria-label={`Workspace ${wsName}`}
              >
                <div className={`ws-header ${isActiveWs ? "active" : ""} ${isConfirmingWs ? "confirming" : ""}`}>
                  <button
                    type="button"
                    className="ws-collapse-btn"
                    onClick={() => toggleCollapse(ws)}
                    aria-expanded={isExpanded}
                    aria-label={`${isExpanded ? "Collapse" : "Expand"} workspace ${wsName}`}
                  >
                    {isExpanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                  </button>

                  <button
                    type="button"
                    className="ws-select-btn"
                    onClick={() => {
                      setConfirmDeleteWs(null);
                      onSelectWorkspace(ws);
                      setCollapsedWorkspaces((prev) => ({ ...prev, [ws]: false }));
                    }}
                    aria-label={`Select workspace ${wsName}`}
                    title={ws}
                  >
                    <Folder size={13} className="ws-folder-icon" />
                    <span className="ws-name">{wsName}</span>
                    <span className="ws-count">{allCount}</span>
                  </button>

                  {isConfirmingWs && onDeleteWorkspace ? (
                    <div
                      className="session-delete-confirm"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <button
                        type="button"
                        className="session-confirm-yes"
                        disabled={isDeletingThisWs}
                        aria-label={`Confirm delete workspace ${wsName}`}
                        title="Confirm delete workspace and its chats (keeps project files on disk)"
                        onClick={() => {
                          setDeletingWs(ws);
                          void Promise.resolve(onDeleteWorkspace(ws)).finally(() => {
                            setDeletingWs(null);
                            setConfirmDeleteWs(null);
                          });
                        }}
                      >
                        <Check size={12} />
                        {isDeletingThisWs ? "..." : "Del"}
                      </button>
                      <button
                        type="button"
                        className="session-confirm-no"
                        disabled={isDeletingThisWs}
                        aria-label={`Cancel delete workspace ${wsName}`}
                        title="Cancel"
                        onClick={() => setConfirmDeleteWs(null)}
                      >
                        <X size={12} />
                      </button>
                    </div>
                  ) : (
                    <>
                      <button
                        type="button"
                        className="ws-add-btn"
                        onClick={(e) => {
                          e.stopPropagation();
                          onNewSession(ws);
                        }}
                        title={`New chat in ${wsName}`}
                        aria-label={`New chat in ${wsName}`}
                      >
                        <Plus size={13} />
                      </button>
                      {canDeleteWs && (
                        <button
                          type="button"
                          className="ws-delete-btn"
                          onClick={(e) => {
                            e.stopPropagation();
                            setConfirmDeleteId(null);
                            setConfirmDeleteWs(ws);
                          }}
                          title="Delete workspace and its chats (keeps project files on disk)"
                          aria-label={`Delete workspace ${wsName}`}
                        >
                          <Trash2 size={12} />
                        </button>
                      )}
                    </>
                  )}
                </div>

                {isExpanded && (
                  <div className="ws-session-list">
                    {chats.length === 0 ? (
                      <div className="ws-empty-row">
                        <span>No chats yet</span>
                        <button
                          type="button"
                          className="ws-empty-start-btn"
                          onClick={() => onNewSession(ws)}
                        >
                          + Start
                        </button>
                      </div>
                    ) : (
                      chats.map((s) => {
                        const isConfirming = confirmDeleteId === s.id;
                        const isDeleting = deletingId === s.id;
                        const title = s.title || "Untitled";
                        const live = liveStatus[s.id];
                        return (
                          <div
                            key={s.id}
                            className={`session-row-wrap ${s.id === activeSessionId ? "active" : ""} ${isConfirming ? "confirming" : ""}`}
                          >
                            <button
                              type="button"
                              className="session-row-main"
                              onClick={() => {
                                setConfirmDeleteId(null);
                                onSelectSession(s);
                              }}
                              title={`${title} · ${s.active_model_id}`}
                            >
                              <div className="session-title-row">
                                <MessageSquare size={12} className="session-row-icon" />
                                <span className="session-title">{title}</span>
                                {live && (
                                  <span
                                    className={`session-live-dot ${live}`}
                                    role="img"
                                    aria-label={LIVE_STATUS_LABELS[live]}
                                    title={LIVE_STATUS_LABELS[live]}
                                  />
                                )}
                              </div>
                              <span className="session-sub mono">
                                {s.active_model_id.split("/").pop()}
                                {s.chat_only ? " · Chat" : ""}
                              </span>
                            </button>

                            {isConfirming ? (
                              <div
                                className="session-delete-confirm"
                                onClick={(e) => e.stopPropagation()}
                              >
                                <button
                                  type="button"
                                  className="session-confirm-yes"
                                  disabled={isDeleting}
                                  aria-label={`Confirm delete chat ${title}`}
                                  title="Confirm delete chat"
                                  onClick={() => {
                                    setDeletingId(s.id);
                                    void Promise.resolve(onDeleteSession(s.id)).finally(() => {
                                      setDeletingId(null);
                                      setConfirmDeleteId(null);
                                    });
                                  }}
                                >
                                  <Check size={12} />
                                  {isDeleting ? "..." : "Del"}
                                </button>
                                <button
                                  type="button"
                                  className="session-confirm-no"
                                  disabled={isDeleting}
                                  aria-label={`Cancel delete chat ${title}`}
                                  title="Cancel"
                                  onClick={() => setConfirmDeleteId(null)}
                                >
                                  <X size={12} />
                                </button>
                              </div>
                            ) : (
                              <button
                                type="button"
                                className="session-delete-btn"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setConfirmDeleteId(s.id);
                                }}
                                aria-label={`Delete chat ${title}`}
                                title="Delete chat"
                              >
                                <Trash2 size={13} />
                              </button>
                            )}
                          </div>
                        );
                      })
                    )}
                  </div>
                )}
              </section>
            );
          })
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
