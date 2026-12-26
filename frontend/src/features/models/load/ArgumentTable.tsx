import { useState } from "react";
import { Check, Copy, Download, Pencil, Plus, RotateCcw, Trash2 } from "lucide-react";
import type { ArgumentOverride, ModelSettingsResponse } from "../../../api/client";

const subject = (flag: string) => flag.replace(/^--no-/, "--");
const FLAG = /^--?[A-Za-z][A-Za-z0-9-]*$/;
const NAME_IT = 'An argument starts with a dash, such as "--threads".';

/** One word of a command line, quoted if it has to be. */
function quote(word: string): string {
  return /^[\w@%+=:,./-]+$/.test(word) ? word : `'${word.replace(/'/g, "'\\''")}'`;
}

interface Edit {
  flag: string;
  value: string;
  isNew: boolean;
}

/** What the engine is started with. What the app sets can be switched off or changed, and more added. */
export function ArgumentTable({
  own,
  plan,
  onChange,
  onRead,
}: {
  /** The arguments changed or added by hand */
  own: ArgumentOverride[];
  plan: ModelSettingsResponse;
  onChange: (next: ArgumentOverride[]) => void;
  /** Reads arguments from a copied command line */
  onRead: (text: string) => Promise<ArgumentOverride[]>;
}) {
  const [editing, setEditing] = useState<Edit | null>(null);
  const [pasting, setPasting] = useState<string | null>(null);
  const [problem, setProblem] = useState("");
  const [copied, setCopied] = useState(false);

  const put = (...changes: ArgumentOverride[]) => {
    const touched = new Set(changes.map((c) => subject(c.flag)));
    onChange([...own.filter((o) => !touched.has(subject(o.flag))), ...changes]);
  };
  const forget = (...flags: string[]) => {
    const gone = new Set(flags.map(subject));
    onChange(own.filter((o) => !gone.has(subject(o.flag))));
  };
  const overridden = new Map(own.map((o) => [subject(o.flag), o]));
  const app = plan.app_arguments.filter((a) => a.flag !== "--model");
  const appSubjects = new Set(app.map((a) => subject(a.flag)));
  const model = plan.app_arguments.find((a) => a.flag === "--model")?.value ?? "";
  const unknown = new Set(plan.unknown);
  const excluded = app.length > 0 && app.every((a) => overridden.get(subject(a.flag))?.enabled === false);

  const line = own
    .filter((o) => o.enabled)
    .flatMap((o) => (o.value ? [o.flag, quote(o.value)] : [o.flag]))
    .join(" ");

  const apply = (e: { preventDefault: () => void }) => {
    e.preventDefault();
    if (!editing) return;
    const flag = editing.flag.trim();
    if (!FLAG.test(flag)) return setProblem(NAME_IT);
    put({ flag, value: editing.value.trim(), enabled: true });
    setEditing(null);
    setProblem("");
  };
  const editor = editing && (
    <tr className="lw-edit">
      <td />
      <td>
        <input
          autoFocus={editing.isNew}
          className="lw-field wide mono"
          aria-label="Argument"
          placeholder="--argument"
          readOnly={!editing.isNew}
          value={editing.flag}
          onChange={(e) => setEditing({ ...editing, flag: e.target.value })}
          onKeyDown={(e) => e.key === "Enter" && apply(e)}
        />
      </td>
      <td>
        <input
          autoFocus={!editing.isNew}
          className="lw-field wide mono"
          aria-label="Value"
          placeholder="value"
          value={editing.value}
          onChange={(e) => setEditing({ ...editing, value: e.target.value })}
          onKeyDown={(e) => e.key === "Enter" && apply(e)}
        />
      </td>
      <td>
        <button type="button" className="lw-reset" aria-label="Set" title="Set" onClick={apply}>
          <Check size={14} />
        </button>
      </td>
    </tr>
  );

  const argument = (flag: string, value: string, fromApp: boolean) => {
    if (editing && !editing.isNew && editing.flag === flag) return <tbody key={flag}>{editor}</tbody>;
    const mine = overridden.get(subject(flag));
    const shown = mine ? { flag: mine.flag, value: mine.value, on: mine.enabled } : { flag, value, on: true };
    return (
      <tbody key={subject(flag)}>
        <tr className={shown.on ? "" : "is-off"}>
          <td>
            <input
              type="checkbox"
              className="ui-checkbox"
              aria-label={`Use ${shown.flag}`}
              checked={shown.on}
              onChange={() => put({ flag: shown.flag, value: shown.value, enabled: !shown.on })}
            />
          </td>
          <td className="lw-flag">{shown.flag}</td>
          <td className="lw-value" title={shown.value}>
            {shown.value}
            {unknown.has(shown.flag) && <span className="tag err">not in this engine</span>}
          </td>
          <td>
            {mine && (
              <button
                type="button"
                className="lw-reset"
                aria-label={fromApp ? `Back to standard for ${shown.flag}` : `Remove ${shown.flag}`}
                title={fromApp ? "Back to standard" : "Remove"}
                onClick={() => forget(shown.flag)}
              >
                {fromApp ? <RotateCcw size={13} /> : <Trash2 size={13} />}
              </button>
            )}
            <button
              type="button"
              className="lw-reset"
              aria-label={`Change ${shown.flag}`}
              title="Change"
              onClick={() => setEditing({ flag: shown.flag, value: shown.value, isNew: false })}
            >
              <Pencil size={13} />
            </button>
          </td>
        </tr>
      </tbody>
    );
  };
  const required: [string, string, boolean][] = [
    ["--model", model, false],
    ["--host", "127.0.0.1", false],
    ["--port", "<dynamic>", true],
    ["--api-key", "<dynamic>", true],
  ];
  const heading = (text: string, extra?: React.ReactNode) => (
    <tbody>
      <tr className="lw-heading">
        <th colSpan={4} scope="colgroup">
          <span>{text}</span>
          {extra}
        </th>
      </tr>
    </tbody>
  );

  return (
    <div className="lw-arguments">
      <p className="lw-warning">
        For people who know llama.cpp. A wrong argument can keep the model from loading or make its answers bad.
        What you set here counts over every other setting, so mention it when you report a problem.
      </p>
      <div className="lw-buttons">
        <button
          type="button"
          className="btn small"
          onClick={() => {
            void navigator.clipboard?.writeText(line).then(() => {
              setCopied(true);
              window.setTimeout(() => setCopied(false), 1400);
            });
          }}
        >
          {copied ? <Check size={13} /> : <Copy size={13} />}
          Export overrides to clipboard
        </button>
        <button
          type="button"
          className="btn small"
          aria-expanded={pasting !== null}
          onClick={() => {
            if (pasting !== null) return setPasting(null);
            setPasting("");
            // Where the clipboard may not be read, the field is there to paste into
            void navigator.clipboard?.readText?.().then(
              (text) => setPasting((now) => (now === "" ? text : now)),
              () => {},
            );
          }}
        >
          <Download size={13} />
          Import overrides from clipboard
        </button>
      </div>
      {pasting !== null && (
        <div className="lw-paste">
          <textarea
            autoFocus
            rows={3}
            className="input-line mono"
            aria-label="Command line"
            placeholder="llama-server --ctx-size 8192 --no-mmap"
            value={pasting}
            onChange={(e) => setPasting(e.target.value)}
          />
          <button
            type="button"
            className="btn small"
            onClick={() => {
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
            Use these
          </button>
        </div>
      )}
      {problem && <p className="error-text">{problem}</p>}
      <table aria-label="Arguments">
        <colgroup>
          <col className="lw-col-tick" />
          <col className="lw-col-flag" />
          <col />
          <col className="lw-col-act" />
        </colgroup>
        <thead>
          <tr>
            <th />
            <th scope="col">Argument</th>
            <th scope="col">Value</th>
            <th />
          </tr>
        </thead>
        {heading("Required by harnassLLM")}
        <tbody>
          {required.map(([flag, value, later]) => (
            <tr key={flag}>
              <td />
              <td className="lw-flag">{flag}</td>
              <td className={`lw-value ${later ? "later" : ""}`} title={value}>
                {value}
              </td>
              <td />
            </tr>
          ))}
        </tbody>
        {heading(
          "harnassLLM configurations",
          <label>
            <input
              type="checkbox"
              className="ui-checkbox"
              checked={excluded}
              onChange={() =>
                excluded
                  ? forget(...app.map((a) => a.flag))
                  : put(...app.map((a) => ({ flag: a.flag, value: a.value, enabled: false })))
              }
            />
            Exclude all
          </label>,
        )}
        {app.map((a) => argument(a.flag, a.value, true))}
        {heading("Additional arguments")}
        {own.filter((o) => !appSubjects.has(subject(o.flag))).map((o) => argument(o.flag, o.value, false))}
        <tbody>
          {editing?.isNew && editor}
          {!editing?.isNew && (
            <tr>
              <td colSpan={4} className="lw-add">
                <button type="button" onClick={() => setEditing({ flag: "", value: "", isNew: true })}>
                  <Plus size={14} />
                  Add argument
                </button>
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}
