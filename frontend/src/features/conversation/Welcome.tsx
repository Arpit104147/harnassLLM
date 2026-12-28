import type { ReactNode } from "react";
import {
  Bug,
  FileText,
  FlaskConical,
  FolderOpen,
  GraduationCap,
  Lightbulb,
  Newspaper,
  Palette,
  PencilLine,
  PlusSquare,
  Route,
  Scale,
  ScanSearch,
  Waypoints,
} from "lucide-react";
import type { AppMode } from "../../state/useHarness";
import { useLook, useLookChosen } from "../../utils/appearance";
import { workspaceDisplayName } from "../../utils/workspace";

/** What the card says, a word about it, and the start of the message it puts in the box */
const IDEAS: Record<AppMode, [typeof Bug, string, string, string][]> = {
  chat: [
    [Lightbulb, "Explain it simply", "Any subject", "Explain this in simple words: "],
    [PencilLine, "Write a message", "Mail, letter or post", "Help me write a short message to "],
    [FileText, "Summarize a text", "Paste or drop a file", "Summarize this text in a few lines:\n\n"],
    [GraduationCap, "Quiz me", "Five questions", "Ask me five questions, one by one, about "],
  ],
  research: [
    [Scale, "Compare two things", "Good and bad sides", "Compare these two, with their strengths and weaknesses: "],
    [Waypoints, "How it works", "And where it is used", "How does it work, and where is it used: "],
    [Newspaper, "What is new", "The latest on a subject", "What is new in "],
    [Route, "Help me decide", "What to think about", "What should I think about before choosing "],
  ],
  code: [
    [ScanSearch, "Explain this project", "How it is built", "Explain how this project is organised"],
    [Bug, "Fix a bug", "Cause first, then repair", "Find the cause of this bug and fix it: "],
    [PlusSquare, "Add a feature", "Say what it should do", "Add this feature: "],
    [FlaskConical, "Write tests", "For a file or a function", "Write tests for "],
  ],
};

/** A greeting that fits the time of the day. */
export function greeting(name: string | undefined, hour = new Date().getHours()): string {
  const words = hour < 5 || hour >= 18 ? "Good evening" : hour < 12 ? "Good morning" : "Good afternoon";
  return name ? `${words}, ${name}` : words;
}

/** Four ways to begin, below the message box. Until a design was chosen, a line says that there are some. */
export function Ideas({
  mode,
  onIdea,
  onDesigns,
}: {
  mode: AppMode;
  onIdea: (text: string) => void;
  /** Opens the page with the designs */
  onDesigns: () => void;
}) {
  const [look, setLook] = useLook();
  const chosen = useLookChosen();
  return (
    <div className="start-foot">
      <div className="start-ideas" role="group" aria-label="Ways to begin">
        {IDEAS[mode].map(([Icon, label, hint, text]) => (
          <button key={label} type="button" className="idea" onClick={() => onIdea(text)}>
            <Icon size={19} strokeWidth={1.8} />
            <span className="idea-name">{label}</span>
            <small aria-hidden="true">{hint}</small>
          </button>
        ))}
      </div>
      {!chosen && (
        <p className="start-note">
          <Palette size={15} aria-hidden="true" />
          The app comes in eight designs.
          <button type="button" className="text-link" onClick={onDesigns}>
            Choose one
          </button>
          <button type="button" className="text-link quiet" onClick={() => setLook(look)}>
            Keep this one
          </button>
        </p>
      )}
    </div>
  );
}

/** Shown above the message box while a conversation has no messages yet. */
export function Welcome({
  mode,
  project,
  name,
  model,
  notes,
  missing,
  firstSetup,
  onOpenProject,
  onSetUp,
  onUseOwnEngine,
  onShowNotes,
}: {
  mode: AppMode;
  project: string;
  /** What to call the user, if they said */
  name?: string;
  /** What the model that will answer does right now */
  model?: string;
  /** The project's own AGENTS.md or CLAUDE.md, if the model gets it */
  notes: { file: string; tokens: number } | null;
  /** What is missing before anything can be asked */
  missing: "server" | "model" | null;
  /** Shown when the model is missing */
  firstSetup: ReactNode;
  onOpenProject: () => void;
  onSetUp: () => void;
  /** Given when the app's own engine is there and could step in */
  onUseOwnEngine?: () => void;
  onShowNotes: () => void;
}) {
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
        <div className="welcome-buttons">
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

  return (
    <div className="welcome">
      <h2>
        {mode === "code"
          ? `What should we do in ${workspaceDisplayName(project)}?`
          : mode === "research"
            ? "What should I look into?"
            : greeting(name)}
      </h2>
      {mode === "research" ? (
        <p className="welcome-text">
          It splits your question into parts, finds out about each and shows its sources. The web only gets
          short search words, never your files or chats.
        </p>
      ) : mode === "chat" ? (
        <p className="welcome-text">{model || "What can I help with?"}</p>
      ) : (
        <p className="welcome-text">
          {notes && (
            <>
              The model starts with this project's{" "}
              <button type="button" onClick={onShowNotes}>
                {notes.file}
              </button>
              , about {notes.tokens} tokens.{" "}
            </>
          )}
          <button type="button" onClick={onOpenProject}>
            <FolderOpen size={14} />
            Work on another project
          </button>
        </p>
      )}
    </div>
  );
}
