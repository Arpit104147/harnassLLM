import { GitBranch, Users } from "lucide-react";
import { type AssistantEntry, answerText } from "../../state/timeline";
import { CopyButton, Markdown } from "./Markdown";

const WAITS = "Keep and Discard are in the Tasks tab";

/** What came of the agents of Multi-Agent Mode, as the app wrote it into the chat when they ended. */
export function AgentsResult({
  entry,
  onFork,
  onOpenTasks,
}: {
  entry: AssistantEntry;
  onFork?: () => void;
  onOpenTasks?: () => void;
}) {
  const text = answerText(entry);
  return (
    <section className="agents-result" aria-label="Result of the agents">
      <div className="agents-result-head">
        <Users size={14} aria-hidden="true" />
        <strong>Agents</strong>
        {entry.agents?.goal && (
          <span className="muted" title={entry.agents.goal}>
            {entry.agents.goal}
          </span>
        )}
      </div>
      <Markdown text={text} />
      <div className="message-actions">
        {onOpenTasks && text.includes(WAITS) && (
          <button type="button" className="btn small" onClick={onOpenTasks}>
            Open the Tasks tab
          </button>
        )}
        <CopyButton text={text} label="Copy the result" />
        {onFork && (
          <button
            type="button"
            className="ghost-btn"
            aria-label="Branch from here"
            title="Branch into a new chat from this result"
            onClick={onFork}
          >
            <GitBranch size={14} />
          </button>
        )}
      </div>
    </section>
  );
}
