import { useState } from "react";
import { Trash2 } from "lucide-react";
import type { TerminalMode } from "../../api/client";
import { Select } from "../../components/Select";
import type { Harness } from "../../state/useHarness";
import { ALWAYS_SAFE, PERMISSIONS } from "../../utils/permissions";
import type { PageProps } from "./draft";
import { SettingRow } from "./SettingRow";

const ACTION_WORDS: Record<string, string> = {
  fs_read: "Read",
  fs_edit: "Edit",
  cmd_exec: "Run",
  network: "Web",
  mcp_tool: "Use",
};

export function PermissionsPage({ draft, set, h }: PageProps & { h: Harness }) {
  const [problem, setProblem] = useState("");
  const revoke = (id: number) => {
    setProblem("");
    void h.revokeRule(id).catch((err) => setProblem(err instanceof Error ? err.message : String(err)));
  };
  return (
    <>
      <SettingRow
        name="What the model may do in new sessions"
        hint={PERMISSIONS.find((p) => p.id === draft.terminal_mode)?.hint}
      >
        <Select<TerminalMode>
          label="What the model may do in new sessions"
          value={draft.terminal_mode}
          options={PERMISSIONS.map((p) => [p.id, p.label])}
          onChange={(terminal_mode) => set({ terminal_mode })}
        />
      </SettingRow>
      <SettingRow wide name="Always allowed" hint={ALWAYS_SAFE}>
        {h.rules.length === 0 && <small className="hint">Nothing yet. "Always allow" in a question adds it here.</small>}
        <ul className="plain-list">
          {h.rules.map((rule) => (
            <li key={rule.id} className="list-row">
              <span className="tag">{ACTION_WORDS[rule.action] ?? rule.action}</span>
              <span className="list-row-text mono" title={rule.workspace_root}>
                {rule.pattern}
              </span>
              <button
                type="button"
                className="ghost-btn"
                aria-label={`Stop allowing ${rule.pattern}`}
                title="Ask again next time"
                onClick={() => revoke(rule.id)}
              >
                <Trash2 size={14} />
              </button>
            </li>
          ))}
        </ul>
        {problem && (
          <p role="alert" className="error-text">
            {problem}
          </p>
        )}
      </SettingRow>
    </>
  );
}
