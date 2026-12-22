import { useState } from "react";
import type { SkillDocument } from "../../api/client";
import { Dialog } from "../../components/Dialog";

type Scope = "workspace" | "global";

/** Read and change the skills: short instructions added only when they fit a message. */
export function SkillsDialog({
  skills,
  onSave,
  onClose,
}: {
  skills: SkillDocument[];
  onSave: (name: string, content: string, scope: Scope) => Promise<void>;
  onClose: () => void;
}) {
  const [name, setName] = useState(skills[0]?.name ?? "");
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [status, setStatus] = useState<{ ok: boolean; text: string } | null>(null);
  const [scope, setScope] = useState<Scope>("workspace");
  const skill = skills.find((s) => s.name === name);
  const text = edits[name] ?? skill?.raw_markdown ?? "";

  const save = async () => {
    try {
      await onSave(name, text, scope);
      setEdits(({ [name]: _saved, ...others }) => others);
      setStatus({ ok: true, text: "Saved" });
    } catch (err) {
      setStatus({ ok: false, text: err instanceof Error ? err.message : String(err) });
    }
  };

  return (
    <Dialog title="Skills" size="large" onClose={onClose}>
      <div className="settings">
        <nav className="settings-nav" role="tablist" aria-label="Skills">
          {skills.map((s) => (
            <button
              key={s.name}
              type="button"
              role="tab"
              aria-selected={s.name === name}
              onClick={() => {
                setName(s.name);
                setStatus(null);
              }}
            >
              {s.name}
            </button>
          ))}
        </nav>
        <div className="settings-page" role="tabpanel">
          <div className="settings-fields">
            <p className="hint">
              {skill?.description ??
                "Short instructions the app adds only when they fit your message."}
            </p>
            <textarea
              className="input-line mono skill-text"
              aria-label="Skill text"
              value={text}
              onChange={(e) => {
                setEdits({ ...edits, [name]: e.target.value });
                setStatus(null);
              }}
            />
          </div>
          <footer className="dialog-foot">
            <select
              className="chip"
              aria-label="Where to save"
              value={scope}
              onChange={(e) => setScope(e.target.value as Scope)}
            >
              <option value="workspace">For this project</option>
              <option value="global">For all projects</option>
            </select>
            {status && (
              <span role="status" className={status.ok ? "ok-text" : "error-text"}>
                {status.text}
              </span>
            )}
            <span className="grow" />
            <button
              type="button"
              className="btn primary"
              disabled={!skill || edits[name] === undefined}
              onClick={() => void save()}
            >
              Save
            </button>
          </footer>
        </div>
      </div>
    </Dialog>
  );
}
