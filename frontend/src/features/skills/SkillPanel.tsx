import { SkillName, skillTitle } from "./SkillName";
import { type FormEvent, useState } from "react";
import { Copy, Pencil, X } from "lucide-react";
import type { SkillDocument } from "../../api/client";
import { Field } from "../../components/Field";
import { DeleteButton } from "../sidebar/SessionRow";
import type { SkillDraft } from "./skillDraft";

export const MODES: Record<SkillDocument["mode"], string> = {
  code: "Code",
  chat: "Chat",
  any: "Chat and Code",
};

/** The app sends no more than this at once, see `_MAX_INLINE_TOKENS` in skills.py */
const LONG = 350;

/** Everything about one skill, and what can be done with it. */
export function SkillInfo({
  skill,
  origin,
  onEdit,
  onDelete,
  onClose,
}: {
  skill: SkillDocument;
  /** Where it comes from, in a word or two */
  origin: string;
  onEdit: () => void;
  onDelete: () => Promise<void>;
  onClose: () => void;
}) {
  const own = skill.source !== "builtin" && !skill.read_only;
  const { triggers = [], examples = [] } = skill;
  return (
    <aside className="model-panel" aria-label={skillTitle(skill.name, [skill])}>
      <header>
        <div>
          <h2>
            <SkillName name={skill.name} skills={[skill]} />
          </h2>
          <p className="muted">
            {origin}, {skill.tokens} tokens when it is used
          </p>
        </div>
        <button type="button" className="ghost-btn" aria-label="Close" onClick={onClose}>
          <X size={16} />
        </button>
      </header>
      <div className="model-panel-body">
        <p>{skill.description || "This skill has no description."}</p>
        <section>
          <h3 className="list-label">What the model is told</h3>
          <pre className="text-box">{skill.procedure}</pre>
        </section>
        {examples.length > 0 && (
          <section>
            <h3 className="list-label">Messages like these get it</h3>
            <ul className="skill-words">
              {examples.map((text) => (
                <li key={text}>{text}</li>
              ))}
            </ul>
          </section>
        )}
        {(triggers.length > 0 || examples.length === 0) && (
          <section>
            <h3 className="list-label">Words that call it</h3>
            <p className="skill-words">
              {triggers.map((t) => t.replace(/!$/, "")).join(", ") ||
                (skill.source === "builtin"
                  ? "None. The app uses it by itself."
                  : "None yet. It is found by its name and description.")}
            </p>
          </section>
        )}
        <dl className="facts">
          <div className="fact">
            <dt>Works in</dt>
            <dd>{MODES[skill.mode]}</dd>
          </div>
          {skill.source !== "builtin" && (
            <div className="fact">
              <dt>File</dt>
              <dd className="path">{skill.path}</dd>
            </div>
          )}
        </dl>
      </div>
      <footer>
        <div className="field-row">
          <button type="button" className="btn wide" onClick={onEdit}>
            {own ? <Pencil size={14} /> : <Copy size={14} />}
            {own ? "Edit" : "Make my own version"}
          </button>
          {own && <DeleteButton what={skillTitle(skill.name, [skill])} onDelete={onDelete} />}
        </div>
      </footer>
    </aside>
  );
}

/** Write or change a skill. */
export function SkillForm({
  draft,
  writing,
  onChange,
  onSave,
  onStopWriting,
  onClose,
}: {
  draft: SkillDraft;
  /** The model is filling the form in right now */
  writing: boolean;
  onChange: (draft: SkillDraft) => void;
  onSave: () => Promise<void>;
  onStopWriting: () => void;
  onClose: () => void;
}) {
  const [error, setError] = useState<string | null>(null);
  const tokens = Math.ceil(draft.procedure.trim().length / 3.7);
  const set = (part: Partial<SkillDraft>) => {
    setError(null);
    onChange({ ...draft, ...part });
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    void onSave().catch((err) => setError(err instanceof Error ? err.message : String(err)));
  };
  return (
    <form className="model-panel" aria-label={draft.isNew ? "New skill" : `Change ${draft.name}`} onSubmit={submit}>
      <header>
        <h2>{draft.isNew ? "New skill" : draft.name}</h2>
        <button type="button" className="ghost-btn" aria-label="Close" onClick={onClose}>
          <X size={16} />
        </button>
      </header>
      <fieldset className="model-panel-body" disabled={writing}>
        {draft.isNew && (
          <Field label="Name" hint="Small letters, numbers and dashes">
            <input
              className="input-line mono"
              placeholder="our-api-rules"
              value={draft.name}
              onChange={(e) => set({ name: e.target.value.toLowerCase().replace(/\s/g, "-") })}
            />
          </Field>
        )}
        <Field label="What it is for">
          <input
            className="input-line"
            placeholder="How we name and test routes in this project"
            value={draft.description}
            onChange={(e) => set({ description: e.target.value })}
          />
        </Field>
        <Field
          label="Words that call it"
          hint={
            draft.standard
              ? "It is still found for the same messages as before. Add words if it should be found more often."
              : "With commas between them. Typing mistakes are fine. A word with ! counts more."
          }
        >
          <textarea
            className="input-line"
            rows={2}
            placeholder="route!, endpoint, new api"
            value={draft.triggers}
            onChange={(e) => set({ triggers: e.target.value })}
          />
        </Field>
        <Field
          label="What to tell the model"
          hint={
            tokens > LONG
              ? `This is long. The model gets the first ${LONG} tokens and reads the rest only if it needs it.`
              : tokens
                ? `About ${tokens} tokens each time it is used`
                : "Short steps work best. It costs tokens only when it is used."
          }
        >
          <textarea
            className="input-line mono"
            rows={9}
            placeholder={"1. Name routes in plural.\n2. Add a test in tests/api.\n3. Run make check."}
            value={draft.procedure}
            onChange={(e) => set({ procedure: e.target.value })}
          />
        </Field>
        <div className="field-row">
          {draft.placeOpen && (
            <Field label="Use it for">
              <select
                className="input-line ui-select"
                value={draft.scope}
                onChange={(e) =>
                  // Chats belong to no project, so a skill of one project only works in Code
                  set(e.target.value === "global" ? { scope: "global" } : { scope: "workspace", mode: "code" })
                }
              >
                <option value="workspace">This project</option>
                <option value="global">All projects</option>
              </select>
            </Field>
          )}
          {(draft.scope === "global" || draft.mode !== "code") && (
            <Field label="Works in">
              <select
                className="input-line ui-select"
                value={draft.mode}
                onChange={(e) => set({ mode: e.target.value as SkillDraft["mode"] })}
              >
                {Object.entries(MODES).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </Field>
          )}
        </div>
      </fieldset>
      <footer>
        {error && (
          <p role="alert" className="error-text">
            {error}
          </p>
        )}
        {writing ? (
          <div className="field-row">
            <span className="spinner" />
            <span role="status">Your model is writing it…</span>
            <span className="grow" />
            <button type="button" className="btn small" onClick={onStopWriting}>
              Stop
            </button>
          </div>
        ) : (
          <button
            type="submit"
            className="btn primary wide"
            disabled={!draft.name.trim() || !draft.procedure.trim()}
          >
            Save
          </button>
        )}
      </footer>
    </form>
  );
}
