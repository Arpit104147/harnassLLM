import { useState } from "react";
import type { AgentWork } from "../../api/agents";
import type { HarnassClient } from "../../api/client";

/** Work of agents that was not merged: where it is, and whether to keep it or to throw it away. */
export function AgentWorkList({ client, work, onDecided }: { client: HarnassClient; work: AgentWork[]; onDecided: () => void }) {
  const [sure, setSure] = useState("");
  const [error, setError] = useState("");
  if (!work.length) return null;
  const decide = (id: string, keep: boolean) => {
    setSure("");
    setError("");
    client.decideAgentWork(id, keep).then(onDecided, (err: unknown) => setError(err instanceof Error ? err.message : String(err)));
  };
  return (
    <section aria-label="Work that was not merged">
      <p className="hint">
        This work of agents was not merged. Each is on a branch of your project; <code>git merge</code> with its name
        brings it in. Keep leaves the branch where it is, Discard deletes it with everything the agent wrote.
      </p>
      <ul className="agent-list">
        {work.map((item) => (
          <li key={item.session_id} className="agent-row">
            <div className="field-row">
              <strong>{item.title}</strong>
              <span className="grow" />
              <button type="button" className="btn small" onClick={() => decide(item.session_id, true)}>
                Keep
              </button>
              {sure === item.session_id ? (
                <button type="button" className="btn small danger" onClick={() => decide(item.session_id, false)}>
                  Delete this work
                </button>
              ) : (
                <button type="button" className="btn small" onClick={() => setSure(item.session_id)}>
                  Discard
                </button>
              )}
            </div>
            <small className="muted">
              <code>{item.branch}</code> in {item.project}
            </small>
          </li>
        ))}
      </ul>
      {error && <p className="error-text">{error}</p>}
    </section>
  );
}
