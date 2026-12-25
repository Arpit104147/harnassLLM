import type { ReactNode } from "react";
import { ArrowRight, Cpu, FolderOpen, MessageCircle } from "lucide-react";
import type { SessionInfo } from "../../api/client";
import type { AppMode } from "../../state/useHarness";
import { useVisualEffects } from "../../utils/appearance";
import { workspaceDisplayName } from "../../utils/workspace";

/** What the button says, and the start of the message it puts in the box */
const IDEAS: Record<AppMode, [string, string][]> = {
  chat: [
    ["Explain something simply", "Explain this in simple words: "],
    ["Write a message", "Help me write a short message to "],
    ["Summarize a text", "Summarize this text in a few lines:\n\n"],
    ["Quiz me", "Ask me five questions, one by one, about "],
  ],
  research: [
    ["Compare two things", "Compare these two, with their strengths and weaknesses: "],
    ["How something works", "How does it work, and where is it used: "],
    ["What is new", "What is new in "],
    ["Help me decide", "What should I think about before choosing "],
  ],
  code: [
    ["Explain this project", "Explain how this project is organised"],
    ["Fix a bug", "Find the cause of this bug and fix it: "],
    ["Add a feature", "Add this feature: "],
    ["Write tests", "Write tests for "],
  ],
};

export interface WelcomeDashboard {
  modelName?: string;
  engineKind?: string;
  ramText?: string;
  cpuPercent?: number;
  recentSessions?: SessionInfo[];
  onOpenSession?: (session: SessionInfo) => void;
  onOpenModels?: () => void;
}

/** Shown while a conversation has no messages yet. */
export function Welcome({
  mode,
  project,
  name,
  notes,
  missing,
  firstSetup,
  dashboard,
  onIdea,
  onOpenProject,
  onSetUp,
  onUseOwnEngine,
  onShowNotes,
}: {
  mode: AppMode;
  project: string;
  /** What to call the user, if they said */
  name?: string;
  /** The project's own AGENTS.md or CLAUDE.md, if the model gets it */
  notes: { file: string; tokens: number } | null;
  /** What is missing before anything can be asked */
  missing: "server" | "model" | null;
  /** Shown when the model is missing */
  firstSetup: ReactNode;
  /** Live snapshot data rendered as lightweight dashboard cards when Visual effects are enabled */
  dashboard?: WelcomeDashboard;
  onIdea: (text: string) => void;
  onOpenProject: () => void;
  onSetUp: () => void;
  /** Given when the app's own engine is there and could step in */
  onUseOwnEngine?: () => void;
  onShowNotes: () => void;
}) {
  const [visualEffects] = useVisualEffects();

  if (missing === "model") return firstSetup;
  if (missing === "server") {
    return (
      <div className="welcome">
        <h2>First, start a model</h2>
        <p className="welcome-text">
          {onUseOwnEngine
            ? "The program you chose for your models does not answer. Start it and turn on its local server, or let this app run the models itself."
            : "Open LM Studio or Unsloth Studio and turn on its local server. This page notices it by itself."}
        </p>
        <div className="ideas">
          {onUseOwnEngine && (
            <button type="button" className="btn primary" onClick={onUseOwnEngine}>
              Use the app's own engine
            </button>
          )}
          <button type="button" className="btn" onClick={onSetUp}>
            Choose another server
          </button>
        </div>
      </div>
    );
  }

  const showDashboard = visualEffects && Boolean(dashboard);
  const recent = (dashboard?.recentSessions ?? []).slice(0, 3);

  return (
    <div className="welcome">
      <h2>
        {mode === "code"
          ? `What should we do in ${workspaceDisplayName(project)}?`
          : mode === "research"
            ? "What should I look into?"
            : name
              ? `What can I do for you, ${name}?`
              : "What can I help with?"}
      </h2>
      {mode === "research" && (
        <p className="welcome-text">
          It splits your question into parts, finds out about each and shows its sources. The web only gets
          short search words, never your files or chats.
        </p>
      )}
      {showDashboard && dashboard && (
        <div className="welcome-dashboard" aria-label="Workspace overview">
          <button
            type="button"
            className="dash-card"
            onClick={() => dashboard.onOpenModels?.()}
          >
            <span className="dash-card-head">
              <Cpu size={14} />
              <span>Model &amp; Memory</span>
              {dashboard.engineKind && <span className="engine-badge">{dashboard.engineKind}</span>}
            </span>
            <strong className="dash-card-value">{dashboard.modelName || "No model loaded"}</strong>
            <span className="dash-card-meta">
              {[
                dashboard.ramText,
                dashboard.cpuPercent != null ? `CPU ${Math.round(dashboard.cpuPercent)}%` : "",
              ]
                .filter(Boolean)
                .join(" · ") || "Local engine ready"}
            </span>
          </button>
          {mode === "code" ? (
            <button type="button" className="dash-card" onClick={onOpenProject}>
              <span className="dash-card-head">
                <FolderOpen size={14} />
                <span>Active Project</span>
              </span>
              <strong className="dash-card-value">{workspaceDisplayName(project)}</strong>
              <span className="dash-card-meta">
                {notes ? `${notes.file} (~${notes.tokens} tokens)` : "Switch project folder"}
              </span>
            </button>
          ) : (
            <div className="dash-card dash-recent">
              <span className="dash-card-head">
                <MessageCircle size={14} />
                <span>{mode === "research" ? "Recent Research" : "Recent Chats"}</span>
              </span>
              {recent.length > 0 ? (
                <ul className="dash-recent-list">
                  {recent.map((s) => (
                    <li key={s.id}>
                      <button
                        type="button"
                        className="dash-recent-item"
                        onClick={() => dashboard.onOpenSession?.(s)}
                      >
                        <span>{s.title || "Untitled"}</span>
                        <ArrowRight size={12} />
                      </button>
                    </li>
                  ))}
                </ul>
              ) : (
                <span className="dash-card-meta">Your latest conversations will show up here.</span>
              )}
            </div>
          )}
        </div>
      )}
      <div className="ideas">
        {IDEAS[mode].map(([label, text]) => (
          <button key={label} type="button" className="idea" onClick={() => onIdea(text)}>
            {label}
          </button>
        ))}
      </div>
      {mode === "code" && notes && !showDashboard && (
        <p className="welcome-note">
          The model starts with this project's{" "}
          <button type="button" onClick={onShowNotes}>
            {notes.file}
          </button>
          , about {notes.tokens} tokens.
        </p>
      )}
      {mode === "code" && !showDashboard && (
        <button type="button" className="btn plain" onClick={onOpenProject}>
          <FolderOpen size={15} />
          Work on another project
        </button>
      )}
    </div>
  );
}
