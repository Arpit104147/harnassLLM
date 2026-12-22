import { useState } from "react";
import { Check, ClipboardPaste, Copy, Pencil, Plus, RotateCcw } from "lucide-react";
import type { ArgumentOverride } from "../../api/client";
import type { ModelDraft } from "./useModels";

const subject = (flag: string) => flag.replace(/^--no-/, "--");
/** Set by the app, so there is nothing to change */
const FIXED = new Set(["--model"]);

/** One word of a command line, quoted if it has to be. */
function quote(word: string): string {
  return /^[\w@%+=:,./-]+$/.test(word) ? word : `'${word.replace(/'/g, "'\\''")}'`;
}

/** What the engine is started with. Every argument can be switched off, changed or added. */
export function ArgumentList({
  draft,
  onRead,
}: {
  draft: ModelDraft;
  /** Reads arguments from a copied command line */
  onRead: (text: string) => Promise<ArgumentOverride[]>;
}) {
  const { settings, plan } = draft;
  const own = settings.load.arguments;
  const [editing, setEditing] = useState<{ flag: string; value: string; isNew: boolean } | null>(null);
  const [pasting, setPasting] = useState<string | null>(null);
  const [problem, setProblem] = useState("");
  const [copied, setCopied] = useState(false);

  const setOwn = (next: ArgumentOverride[]) =>
    draft.change({ ...settings, load: { ...settings.load, arguments: next } });
  const put = (...changes: ArgumentOverride[]) => {
    const touched = new Set(changes.map((c) => subject(c.flag)));
    setOwn([...own.filter((o) => !touched.has(subject(o.flag))), ...changes]);
  };
  const forget = (flag: string) => setOwn(own.filter((o) => subject(o.flag) !== subject(flag)));

  const rows = [
    ...plan.arguments.map((a) => ({ flag: a.flag, value: a.value, on: true, own: a.by_hand })),
    ...own.filter((o) => !o.enabled).map((o) => ({ flag: o.flag, value: o.value, on: false, own: true })),
  ];
  const unknown = new Set(plan.unknown);
  const commandLine = rows
    .filter((r) => r.on)
    .flatMap((r) => (r.value ? [r.flag, quote(r.value)] : [r.flag]))
    .join(" ");

  return (
    <section className="setting-group" aria-label="llama.cpp arguments">
      <div className="field-row">
        <h3>llama.cpp arguments</h3>
        <span className="grow" />
        <button
          type="button"
          className="btn small"
          onClick={() => {
            void navigator.clipboard?.writeText(commandLine).then(() => {
              setCopied(true);
              window.setTimeout(() => setCopied(false), 1400);
            });
          }}
        >
          {copied ? <Check size={13} /> : <Copy size={13} />}
          Copy
        </button>
        <button type="button" className="btn small" onClick={() => setPasting(pasting === null ? "" : null)}>
          <ClipboardPaste size={13} />
          Paste
        </button>
      </div>

      {pasting !== null && (
        <form
          className="argument-paste"
          onSubmit={(e) => {
            e.preventDefault();
            onRead(pasting)
              .then((found) => {
                if (found.length === 0) throw new Error("There are no arguments in this text.");
                put(...found);
                setPasting(null);
                setProblem("");
              })
              .catch((err) => setProblem(err instanceof Error ? err.message : String(err)));
          }}
        >
          <textarea
            autoFocus
            rows={3}
            className="input-line mono"
            aria-label="Command line"
            placeholder="llama-server --ctx-size 8192 --no-mmap"
            value={pasting}
            onChange={(e) => setPasting(e.target.value)}
          />
          {problem && <p className="error-text">{problem}</p>}
          <div className="field-row">
            <span className="grow" />
            <button type="submit" className="btn small primary">
              Use these
            </button>
          </div>
        </form>
      )}

      <ul className="plain-list">
        {rows.map((row) =>
          editing && !editing.isNew && editing.flag === row.flag ? null : (
            <li key={row.flag} className={`argument ${row.on ? "" : "is-off"}`}>
              <input
                type="checkbox"
                aria-label={`Use ${row.flag}`}
                checked={row.on}
                disabled={FIXED.has(row.flag)}
                onChange={() => put({ flag: row.flag, value: row.value, enabled: !row.on })}
              />
              <span className="argument-flag">{row.flag}</span>
              <span className="argument-value" title={row.value}>
                {row.value}
              </span>
              {row.own && (
                <button
                  type="button"
                  className="ghost-btn"
                  aria-label={`Back to standard for ${row.flag}`}
                  title="Back to standard"
                  onClick={() => forget(row.flag)}
                >
                  <RotateCcw size={13} />
                </button>
              )}
              {!FIXED.has(row.flag) && (
                <button
                  type="button"
                  className="ghost-btn"
                  aria-label={`Change ${row.flag}`}
                  title="Change"
                  onClick={() => setEditing({ flag: row.flag, value: row.value, isNew: false })}
                >
                  <Pencil size={13} />
                </button>
              )}
            </li>
          ),
        )}
        {[...unknown].map((flag) => (
          <li key={flag} className="argument is-off" title="This engine version does not know it">
            <span className="argument-flag">{flag}</span>
            <span className="tag err">not in this engine</span>
            <button type="button" className="ghost-btn" aria-label={`Remove ${flag}`} onClick={() => forget(flag)}>
              <RotateCcw size={13} />
            </button>
          </li>
        ))}
      </ul>

      {editing ? (
        <form
          className="argument-edit"
          onSubmit={(e) => {
            e.preventDefault();
            const flag = editing.flag.trim();
            if (!/^--?[A-Za-z][A-Za-z0-9-]*$/.test(flag)) {
              setProblem('An argument starts with a dash, such as "--threads".');
              return;
            }
            put({ flag, value: editing.value.trim(), enabled: true });
            setEditing(null);
            setProblem("");
          }}
        >
          <input
            autoFocus={editing.isNew}
            className="input-line mono"
            aria-label="Argument"
            placeholder="--argument"
            readOnly={!editing.isNew}
            value={editing.flag}
            onChange={(e) => setEditing({ ...editing, flag: e.target.value })}
          />
          <input
            autoFocus={!editing.isNew}
            className="input-line mono"
            aria-label="Value"
            placeholder="value"
            value={editing.value}
            onChange={(e) => setEditing({ ...editing, value: e.target.value })}
          />
          <button type="submit" className="btn small primary">
            Set
          </button>
          <button type="button" className="btn small plain" onClick={() => setEditing(null)}>
            Cancel
          </button>
          {problem && <p className="error-text">{problem}</p>}
        </form>
      ) : (
        <button
          type="button"
          className="text-link"
          onClick={() => setEditing({ flag: "", value: "", isNew: true })}
        >
          <Plus size={14} />
          Add argument
        </button>
      )}
    </section>
  );
}
