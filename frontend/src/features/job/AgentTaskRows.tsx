import { AGENT_ROLES } from "../../api/agents";
import { Select } from "../../components/Select";
import { type TaskDraft, waitsFor } from "./agentTasks";

/** The tasks before the start: who does each one, which files it may change, and what it waits for. */
export function AgentTaskRows({
  tasks,
  ofJob,
  onChange,
}: {
  tasks: TaskDraft[];
  /** They come from the long job, so each can be left out, and its files are set here */
  ofJob: boolean;
  onChange: (tasks: TaskDraft[]) => void;
}) {
  const edit = (id: string, patch: Partial<TaskDraft>) =>
    onChange(tasks.map((task) => (task.id === id ? { ...task, ...patch } : task)));
  return (
    <ol className="agent-list" aria-label="Tasks for the agents">
      {tasks.map((task) => {
        const others = tasks.filter((other) => other.id !== task.id && other.taken);
        const waits = others.filter((other) => task.waits.includes(other.id));
        return (
          <li key={task.id} className="agent-row agent-task">
            <div className="field-row">
              {ofJob ? (
                <label className="field-row agent-task-title">
                  <input type="checkbox" checked={task.taken} onChange={(e) => edit(task.id, { taken: e.target.checked })} />
                  <span>{task.title}</span>
                </label>
              ) : (
                <span className="agent-task-title">{task.title}</span>
              )}
              <span className="grow" />
              {task.taken && (
                <Select
                  label={`Role for ${task.title}`}
                  value={task.role}
                  options={AGENT_ROLES.map((role) => [role, role])}
                  onChange={(role) => edit(task.id, { role })}
                />
              )}
            </div>
            {task.taken && ofJob && (
              <input
                className="input-line mono"
                aria-label={`Files that ${task.title} may change`}
                placeholder="Files it may change, with commas. Empty: any file"
                value={task.files}
                onChange={(e) => edit(task.id, { files: e.target.value })}
              />
            )}
            {task.taken && others.length > 0 && (
              <details className="agent-waits">
                <summary>{waits.length ? `Waits for: ${waits.map((other) => other.title).join(", ")}` : "Waits for no other task"}</summary>
                <fieldset aria-label={`What ${task.title} waits for`}>
                  {others.map((other) => {
                    const circle = waitsFor(tasks, other.id, task.id);
                    return (
                      <label key={other.id} className="field-row" title={circle ? "That task waits for this one" : undefined}>
                        <input
                          type="checkbox"
                          checked={task.waits.includes(other.id)}
                          disabled={circle}
                          onChange={(e) =>
                            edit(task.id, {
                              waits: e.target.checked ? [...task.waits, other.id] : task.waits.filter((id) => id !== other.id),
                            })
                          }
                        />
                        {other.title}
                      </label>
                    );
                  })}
                </fieldset>
              </details>
            )}
          </li>
        );
      })}
    </ol>
  );
}
