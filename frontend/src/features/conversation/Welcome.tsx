import type { ReactNode } from "react";
import { FolderOpen } from "lucide-react";
import type { AppMode } from "../../state/useHarness";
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

/** Shown while a conversation has no messages yet. */
export function Welcome({
  mode,
  project,
  name,
  notes,
  missing,
  firstSetup,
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
  onIdea: (text: string) => void;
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
      <div className="ideas">
        {IDEAS[mode].map(([label, text]) => (
          <button key={label} type="button" className="idea" onClick={() => onIdea(text)}>
            {label}
          </button>
        ))}
      </div>
      {mode === "code" && notes && (
        <p className="welcome-note">
          The model starts with this project's{" "}
          <button type="button" onClick={onShowNotes}>
            {notes.file}
          </button>
          , about {notes.tokens} tokens.
        </p>
      )}
      {mode === "code" && (
        <button type="button" className="btn plain" onClick={onOpenProject}>
          <FolderOpen size={15} />
          Work on another project
        </button>
      )}
    </div>
  );
}
