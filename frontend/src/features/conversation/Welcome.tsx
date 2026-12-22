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
  noModels,
  onIdea,
  onOpenProject,
  onSetUp,
}: {
  mode: AppMode;
  project: string;
  noModels: boolean;
  onIdea: (text: string) => void;
  onOpenProject: () => void;
  onSetUp: () => void;
}) {
  if (noModels) {
    return (
      <div className="welcome">
        <h2>First, start a model</h2>
        <p className="welcome-text">
          Open LM Studio or Unsloth Studio and turn on its local server. This page notices it by
          itself.
        </p>
        <button type="button" className="btn" onClick={onSetUp}>
          Choose another server
        </button>
      </div>
    );
  }
  return (
    <div className="welcome">
      <h2>
        {mode === "chat" ? "What can I help with?" : `What should we do in ${workspaceDisplayName(project)}?`}
      </h2>
      <div className="ideas">
        {IDEAS[mode].map(([label, text]) => (
          <button key={label} type="button" className="idea" onClick={() => onIdea(text)}>
            {label}
          </button>
        ))}
      </div>
      {mode === "code" && (
        <button type="button" className="btn plain" onClick={onOpenProject}>
          <FolderOpen size={15} />
          Work on another project
        </button>
      )}
    </div>
  );
}
