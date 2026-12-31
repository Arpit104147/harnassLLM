import { useCallback, useEffect, useState } from "react";
import { AGENTS_CHANGED, type AgentWork, type MultiAgentLimits, type MultiAgentSettings } from "../../api/agents";
import type { HarnassClient } from "../../api/client";
import { Choice } from "../../components/Choice";
import { Dialog } from "../../components/Dialog";
import { AgentWorkList } from "../job/AgentWorkList";
import { Switch } from "../models/load/controls";
import { SettingRow } from "./SettingRow";

const LIMITS = [
  ["multi_agent_max_agents", "Most agents in one run", "Each agent is a model session of its own.", 1, 12, 1],
  ["multi_agent_max_parallel", "Most agents at the same time", "Only in parallel mode.", 1, 6, 1],
  ["multi_agent_max_tokens", "Token budget of one run", "No new request starts when the requests that ran and those still running could pass it.", 1000, 100_000_000, 1000],
  ["multi_agent_max_cost", "Spending limit of one run", "In the currency of the service. This is an estimate; the provider may bill slightly more. Where a service does not tell its prices, only the token and time limits count.", 0.01, 1000, 0.01],
  ["multi_agent_max_minutes", "Most minutes for one run", "When the time is up, every agent stops.", 1, 1440, 1],
] as const;

const limitsOf = (s: MultiAgentSettings): MultiAgentLimits => ({
  multi_agent_mode: s.multi_agent_mode,
  multi_agent_max_agents: s.multi_agent_max_agents,
  multi_agent_max_parallel: s.multi_agent_max_parallel,
  multi_agent_max_tokens: s.multi_agent_max_tokens,
  multi_agent_max_cost: s.multi_agent_max_cost,
  multi_agent_max_minutes: s.multi_agent_max_minutes,
});

/** Turning it on shows the warning, and only a tick and a press of the user turn it on. */
function Warning({ settings, onAccept, onCancel }: { settings: MultiAgentSettings; onAccept: () => void; onCancel: () => void }) {
  const [accepted, setAccepted] = useState(false);
  return (
    <Dialog title={settings.warning_title} size="small" onClose={onCancel}>
      <div className="dialog-body">
        <p className="confirm-message">
          <strong>{settings.warning_title}</strong>
        </p>
        <p className="confirm-message">{settings.warning_text}</p>
        <label className="field-row">
          <input type="checkbox" checked={accepted} onChange={(e) => setAccepted(e.target.checked)} />
          <span>I understand and accept the additional costs</span>
        </label>
      </div>
      <footer className="dialog-foot">
        <button type="button" className="btn plain" data-focus onClick={onCancel}>
          Cancel
        </button>
        <button type="button" className="btn danger" disabled={!accepted} onClick={onAccept}>
          Turn on Multi-Agent Mode
        </button>
      </footer>
    </Dialog>
  );
}

/** Multi-Agent Mode: off until the user turns it on here. Only for models at a cloud service. */
export function AgentsPage({ client }: { client: HarnassClient }) {
  const [settings, setSettings] = useState<MultiAgentSettings | null>(null);
  const [draft, setDraft] = useState<MultiAgentLimits | null>(null);
  const [asking, setAsking] = useState(false);
  const [status, setStatus] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [work, setWork] = useState<AgentWork[]>([]);
  const lookForWork = useCallback(() => void client.keptAgentWork?.().then(setWork, () => setWork([])), [client]);
  useEffect(lookForWork, [lookForWork]);

  const take = (next: MultiAgentSettings) => {
    setSettings(next);
    setDraft(limitsOf(next));
  };
  useEffect(() => {
    client.getMultiAgent().then(take, (err: unknown) => setStatus({ ok: false, text: String(err) }));
  }, [client]);
  if (!settings || !draft) return status ? <p className="error-text">{status.text}</p> : null;

  const change = async (answer: Promise<MultiAgentSettings>, done: string) => {
    setBusy(true);
    try {
      take(await answer);
      setStatus({ ok: true, text: done });
      window.dispatchEvent(new Event(AGENTS_CHANGED));
    } catch (err) {
      setStatus({ ok: false, text: err instanceof Error ? err.message : String(err) });
    } finally {
      setBusy(false);
    }
  };
  const saved = limitsOf(settings);
  const unsaved = (Object.keys(draft) as (keyof MultiAgentLimits)[]).some((key) => draft[key] !== saved[key]);
  const on = settings.multi_agent_enabled;

  return (
    <>
      <p className="hint">
        Several AI agents with roles, such as architect, developer, reviewer and tester, work on one goal. Only for a
        model at a cloud service: a model on this computer never starts agents. The model of the chat is used, never
        another one, and every request shows in the usage.
      </p>
      <SettingRow
        name="Multi-Agent Mode"
        hint={
          on
            ? `On since ${new Date(settings.multi_agent_confirmed).toLocaleString()}. ${settings.note ?? ""}`
            : "Off. Turning it on shows a warning first."
        }
      >
        <Switch
          label="Multi-Agent Mode"
          on={on}
          onChange={(next) =>
            next ? setAsking(true) : void change(client.changeMultiAgent({ enabled: false }), "Multi-Agent Mode is off")
          }
        />
      </SettingRow>
      <SettingRow name="How the agents work" hint="In turn: one after the other, each hands over to the next. In parallel: independent tasks at once, each in its own Git worktree.">
        <Choice
          label="How the agents work"
          options={[
            ["sequential", "In turn"],
            ["parallel", "In parallel"],
          ]}
          value={draft.multi_agent_mode}
          onChange={(mode) => setDraft({ ...draft, multi_agent_mode: mode })}
        />
      </SettingRow>
      {LIMITS.map(([key, name, hint, min, max, step]) => (
        <SettingRow key={key} name={name} hint={hint}>
          {(id, hintId) => (
            <input
              id={id}
              aria-describedby={hintId}
              type="number"
              className="input-line number"
              min={min}
              max={max}
              step={step}
              value={draft[key]}
              onChange={(e) => setDraft({ ...draft, [key]: Number(e.target.value) })}
            />
          )}
        </SettingRow>
      ))}
      {(unsaved || status) && (
        <div className="field-row">
          <span role="status" className={status ? (status.ok ? "ok-text" : "error-text") : "muted"}>
            {status?.text ?? "Not saved yet"}
          </span>
          <span className="grow" />
          {unsaved && (
            <>
              <button type="button" className="btn plain" disabled={busy} onClick={() => setDraft(saved)}>
                Discard
              </button>
              <button type="button" className="btn primary" disabled={busy} onClick={() => void change(client.changeMultiAgent(draft), "Saved")}>
                Save
              </button>
            </>
          )}
        </div>
      )}
      <AgentWorkList client={client} work={work} onDecided={lookForWork} />
      {asking && (
        <Warning
          settings={settings}
          onCancel={() => setAsking(false)}
          onAccept={() => {
            setAsking(false);
            void change(
              client.changeMultiAgent({ enabled: true, confirmation: `${settings.warning_title} ${settings.warning_text}` }),
              "Multi-Agent Mode is on",
            );
          }}
        />
      )}
    </>
  );
}
