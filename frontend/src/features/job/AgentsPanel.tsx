import { useCallback, useEffect, useState } from "react";
import {
  AGENT_ROLES,
  type AgentProgress,
  type AgentRole,
  type AgentsStatus,
  type AgentTaskRequest,
  type MultiAgentSettings,
} from "../../api/agents";
import { Field } from "../../components/Field";
import type { Harness } from "../../state/useHarness";

const ENDED = new Set(["done", "failed", "cancelled", "blocked", "stopped", "conflict", "merged"]);
const STATUS: Record<string, string> = {
  waiting: "Waiting",
  running: "Working",
  done: "Done",
  merged: "Merged",
  failed: "Failed",
  cancelled: "Cancelled",
  blocked: "Blocked",
  stopped: "Stopped",
  conflict: "Conflict",
};

/** "Title: file, folder" per line. Without a colon, the agent may change any file. */
export function readTasks(text: string): AgentTaskRequest[] {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => {
      const [title, files = ""] = line.split(/:(.*)/s, 2);
      const owned = files.split(",").map((f) => f.trim()).filter(Boolean);
      return { title: title.trim(), files: owned };
    });
}

function AgentRow({ agent, onCancel }: { agent: AgentProgress; onCancel?: () => void }) {
  return (
    <li className="agent-row">
      <div className="field-row">
        <strong>
          {agent.number}. {agent.role}
        </strong>
        <span className="muted">{STATUS[agent.status] ?? agent.status}</span>
        <span className="grow" />
        <span className="muted">
          {agent.tokens.toLocaleString()} tokens · {agent.cost.toFixed(4)} · {agent.requests} requests
          {agent.in_flight > 0 ? `, ${agent.in_flight} running` : ""}
        </span>
        {onCancel && !ENDED.has(agent.status) && (
          <button type="button" className="btn small" onClick={onCancel}>
            Cancel
          </button>
        )}
      </div>
      {agent.title && <small className="muted">{agent.title}</small>}
      {agent.note && <p className="hint">{agent.note}</p>}
    </li>
  );
}

/** The agents of Multi-Agent Mode in this chat: start them, see each one's progress and usage, cancel one or all. */
export function AgentsPanel({ h }: { h: Harness }) {
  const client = h.client;
  const sessionId = h.activeSession?.id;
  const [status, setStatus] = useState<AgentsStatus | null>(null);
  const [settings, setSettings] = useState<MultiAgentSettings | null>(null);
  const [goal, setGoal] = useState("");
  const [roles, setRoles] = useState<AgentRole[]>(["architect", "developer", "reviewer", "tester"]);
  const [tasks, setTasks] = useState("");
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    if (!client || !sessionId) return;
    try {
      setStatus(await client.agentsStatus(sessionId));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [client, sessionId]);
  useEffect(() => {
    void refresh();
    client?.getMultiAgent?.().then(setSettings, () => setSettings(null));
  }, [refresh, client]);
  useEffect(() => {
    if (!status?.running) return;
    const timer = window.setInterval(() => void refresh(), 2000);
    return () => window.clearInterval(timer);
  }, [status?.running, refresh]);

  if (!client || !sessionId || !status || (!status.allowed && !status.run)) return null;
  const attempt = (work: Promise<AgentsStatus>) =>
    void work.then(setStatus, (err: unknown) => setError(err instanceof Error ? err.message : String(err)));
  const run = status.run;
  const parallel = settings?.multi_agent_mode === "parallel";
  const start = () => {
    setError("");
    attempt(
      client.startAgents(sessionId, parallel ? { goal, mode: "parallel", tasks: readTasks(tasks) } : { goal, mode: "sequential", roles }),
    );
  };

  return (
    <section className="agents-panel" aria-label="Agents">
      <div className="settings-group-title">Agents</div>
      {run && (
        <>
          <div className="field-row" role="status">
            <strong>{STATUS[run.status] ?? run.status}</strong>
            <span className="grow" />
            <span className="muted">
              {run.used_tokens.toLocaleString()} of {run.limits.max_tokens.toLocaleString()} tokens ·{" "}
              {run.used_cost.toFixed(4)} of {run.limits.max_cost} ({run.spend_note})
              {run.in_flight > 0 ? ` · ${run.in_flight} requests running` : ""}
            </span>
            {status.running && (
              <button type="button" className="btn small" onClick={() => attempt(client.cancelAgents(sessionId))}>
                Cancel all
              </button>
            )}
          </div>
          {run.note && <p className="hint">{run.note}</p>}
          <ol className="agent-list">
            {run.agents.map((agent) => (
              <AgentRow
                key={agent.id}
                agent={agent}
                onCancel={status.running ? () => attempt(client.cancelAgents(sessionId, agent.id)) : undefined}
              />
            ))}
          </ol>
        </>
      )}
      {status.allowed && !status.running && (
        <div className="job-list">
          <Field label="Goal for the agents" hint="Uses the model of this chat. Each agent's requests count against the limits in Settings.">
            <textarea className="input-line" rows={3} value={goal} onChange={(e) => setGoal(e.target.value)} />
          </Field>
          {parallel ? (
            <Field label="Tasks, one per line" hint="Title: the files it may change. They run at once, each in its own Git worktree.">
              <textarea className="input-line mono" rows={4} value={tasks} onChange={(e) => setTasks(e.target.value)} />
            </Field>
          ) : (
            <fieldset className="field-row" aria-label="Roles in turn">
              {AGENT_ROLES.map((role) => (
                <label key={role} className="field-row">
                  <input
                    type="checkbox"
                    checked={roles.includes(role)}
                    onChange={(e) =>
                      setRoles(e.target.checked ? AGENT_ROLES.filter((r) => r === role || roles.includes(r)) : roles.filter((r) => r !== role))
                    }
                  />
                  {role}
                </label>
              ))}
            </fieldset>
          )}
          <button
            type="button"
            className="btn primary"
            disabled={!goal.trim() || (parallel ? !readTasks(tasks).length : !roles.length)}
            onClick={start}
          >
            Start agents
          </button>
        </div>
      )}
      {error && <p className="error-text">{error}</p>}
    </section>
  );
}
