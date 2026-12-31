import { useCallback, useEffect, useState } from "react";
import {
  AGENT_ROLES,
  AGENTS_CHANGED,
  AGENTS_STARTED,
  type AgentProgress,
  type AgentRole,
  type AgentsStatus,
  type MultiAgentSettings,
  type StartAgents,
} from "../../api/agents";
import { Field } from "../../components/Field";
import type { Harness } from "../../state/useHarness";
import { AgentTaskRows } from "./AgentTaskRows";
import { AgentWorkList } from "./AgentWorkList";
import { type TaskDraft, draftsOfJob, draftsOfText, requestOf } from "./agentTasks";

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

function AgentRow({ agent, priced, onCancel }: { agent: AgentProgress; priced: boolean; onCancel?: () => void }) {
  return (
    <li className="agent-row">
      <div className="field-row">
        <strong>
          {agent.number}. {agent.role}
        </strong>
        <span className="muted">{STATUS[agent.status] ?? agent.status}</span>
        <span className="grow" />
        <span className="muted">
          {agent.tokens.toLocaleString()} tokens · {priced ? agent.cost.toFixed(4) : "price unknown"} · {agent.requests} requests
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
      {!!agent.refused && (
        <p className="hint">
          {agent.refused === 1 ? "1 action was" : `${agent.refused} actions were`} refused, because the permission mode of this
          chat asks first and nobody can answer for an agent.
        </p>
      )}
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
  const [text, setText] = useState("");
  const [typed, setTyped] = useState<TaskDraft[]>([]);
  /** The ready tasks of the long job, once the user wants to use them. They take the place of the typed ones */
  const [ofJob, setOfJob] = useState<TaskDraft[] | null>(null);
  const [error, setError] = useState("");

  /** Changes with the list of the long job, but not all the time while the job runs */
  const jobAsOf = h.live ? "" : (h.job?.current?.updated_at ?? "");

  const refresh = useCallback(async () => {
    if (!client || !sessionId) return;
    try {
      setStatus(await client.agentsStatus(sessionId));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [client, sessionId]);
  useEffect(() => {
    const look = () => {
      void refresh();
      client?.getMultiAgent?.().then(setSettings, () => setSettings(null));
    };
    look();
    window.addEventListener(AGENTS_CHANGED, look);
    return () => window.removeEventListener(AGENTS_CHANGED, look);
  }, [refresh, client, jobAsOf]);
  useEffect(() => {
    if (!status?.running) return;
    const timer = window.setInterval(() => void refresh(), 2000);
    return () => window.clearInterval(timer);
  }, [status?.running, refresh]);

  // The job can change while its tasks stand here. What was chosen for those that are still ready stays
  const ready = status?.job_tasks;
  const most = settings?.multi_agent_max_agents ?? 12;
  useEffect(() => {
    if (ready && !status?.running) setOfJob((now) => (now && ready.length ? draftsOfJob(ready, 0, now) : null));
  }, [ready, status?.running]);

  if (!client || !sessionId || !status || (!status.allowed && !status.run && !status.kept?.length)) return null;
  const attempt = (work: Promise<AgentsStatus>) =>
    void work.then(setStatus, (err: unknown) => setError(err instanceof Error ? err.message : String(err)));
  const run = status.run;
  const parallel = settings?.multi_agent_mode === "parallel" || ofJob !== null;
  const tasks = ofJob ?? typed;
  const chosen = tasks.filter((task) => task.taken).length;
  const start = () => {
    setError("");
    const body: StartAgents = parallel
      ? { goal, mode: "parallel", tasks: requestOf(tasks), ...(ofJob && { from_job: true }) }
      : { goal, mode: "sequential", roles };
    attempt(
      client.startAgents(sessionId, body).then(
        (next) => {
          setOfJob(null);
          window.dispatchEvent(new Event(AGENTS_STARTED));
          return next;
        },
        (err: unknown) => {
          void refresh(); // the job may have changed, and then these are not its tasks any more
          throw err;
        },
      ),
    );
  };
  /** Fill in the job's tasks as they are now, also with what was just typed into its list. */
  const takeFromJob = async () => {
    setError("");
    await h.job?.save?.(sessionId);
    const next = await client.agentsStatus(sessionId);
    setOfJob(next.job_tasks?.length ? draftsOfJob(next.job_tasks, most) : null);
    if (!goal.trim()) setGoal(h.job?.current?.goal ?? "");
    return next;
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
              {run.price_note ? "price unknown" : `${run.used_cost.toFixed(4)} of ${run.limits.max_cost} (${run.spend_note})`}
              {run.in_flight > 0 ? ` · ${run.in_flight} requests running` : ""}
            </span>
            {status.running && (
              <button type="button" className="btn small" onClick={() => attempt(client.cancelAgents(sessionId))}>
                Cancel all
              </button>
            )}
          </div>
          {run.note && <p className="hint">{run.note}</p>}
          {run.price_note && <p className="hint">{run.price_note}</p>}
          <ol className="agent-list">
            {run.agents.map((agent) => (
              <AgentRow
                key={agent.id}
                agent={agent}
                priced={!run.price_note}
                onCancel={status.running ? () => attempt(client.cancelAgents(sessionId, agent.id)) : undefined}
              />
            ))}
          </ol>
        </>
      )}
      <AgentWorkList client={client} work={status.kept ?? []} onDecided={() => void refresh()} />
      {status.allowed && !status.running && (
        <div className="job-list">
          {status.price_note && <p className="hint">{status.price_note}</p>}
          <Field label="Goal for the agents" hint="Uses the model of this chat. Each agent's requests count against the limits in Settings.">
            <textarea className="input-line" rows={3} value={goal} onChange={(e) => setGoal(e.target.value)} />
          </Field>
          {!ofJob && !!ready?.length && (
            <div>
              <button type="button" className="btn" onClick={() => attempt(takeFromJob())}>
                {ready.length === 1 ? "Use the ready task of the long job" : `Use the ${ready.length} ready tasks of the long job`}
              </button>
            </div>
          )}
          {ofJob && (
            <p className="hint">
              Ready tasks of the long job. Each one gets an agent in its own Git worktree, at most{" "}
              {settings?.multi_agent_max_parallel ?? 1} at once. What they finish is ticked in the job.
            </p>
          )}
          {parallel && !ofJob && (
            <Field label="Tasks, one per line" hint="Title: the files it may change. They run at once, each in its own Git worktree.">
              <textarea
                className="input-line mono"
                rows={4}
                value={text}
                onChange={(e) => {
                  setText(e.target.value);
                  setTyped(draftsOfText(e.target.value, typed));
                }}
              />
            </Field>
          )}
          {parallel ? (
            <>
              {tasks.length > 0 && <AgentTaskRows tasks={tasks} ofJob={ofJob !== null} onChange={ofJob ? setOfJob : setTyped} />}
              {settings && chosen > most && (
                <p className="hint" role="status">
                  A run has at most {most} {most === 1 ? "agent" : "agents"}, as set in Settings. Leave out {chosen - most}.
                </p>
              )}
            </>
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
          <div className="field-row">
            <button
              type="button"
              className="btn primary"
              disabled={!goal.trim() || (parallel ? !chosen || chosen > most : !roles.length)}
              onClick={start}
            >
              Start agents
            </button>
            {ofJob && (
              <button type="button" className="btn plain" onClick={() => setOfJob(null)}>
                Do not use the job's tasks
              </button>
            )}
          </div>
        </div>
      )}
      {error && <p className="error-text">{error}</p>}
    </section>
  );
}
