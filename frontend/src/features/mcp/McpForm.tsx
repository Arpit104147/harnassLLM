import { useState } from "react";
import { Plus, X } from "lucide-react";
import type { ChangeMcpServer, McpServer } from "../../api/client";
import { Field } from "../../components/Field";

const EXAMPLE = `{
  "mcpServers": {
    "files": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "/home/you/Documents"]
    }
  }
}`;

type Kind = "program" | "address";
interface Row {
  name: string;
  value: string;
  saved: boolean;
}

function Choice<T extends string>({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: [T, string][];
  value: T;
  onChange: (value: T) => void;
}) {
  return (
    <div className="mode-switch" role="radiogroup" aria-label={label}>
      {options.map(([id, text]) => (
        <button key={id} type="button" role="radio" aria-checked={value === id} onClick={() => onChange(id)}>
          {text}
        </button>
      ))}
    </div>
  );
}

/** Adds a server from the text of a guide or from a form. With `server`, it changes that one. */
export function McpForm({
  server,
  onAdd,
  onChange,
  onClose,
}: {
  server: McpServer | null;
  onAdd: (text: string) => Promise<void>;
  onChange: (parts: ChangeMcpServer) => Promise<void>;
  onClose: () => void;
}) {
  const [pasting, setPasting] = useState(!server);
  const [text, setText] = useState("");
  const [name, setName] = useState(server?.name ?? "");
  const [kind, setKind] = useState<Kind>(server?.url ? "address" : "program");
  const [command, setCommand] = useState(server?.command ?? "");
  const [url, setUrl] = useState(server?.url ?? "");
  const [rows, setRows] = useState<Row[]>(
    server?.keys.length
      ? server.keys.map((key) => ({ name: key.name, value: "", saved: !key.missing }))
      : [{ name: "", value: "", saved: false }],
  );
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);

  const isProgram = kind === "program";
  const ready = pasting ? text.trim() : (server || name.trim()) && (isProgram ? command : url).trim();
  const setRow = (index: number, patch: Partial<Row>) =>
    setRows(rows.map((row, i) => (i === index ? { ...row, ...patch } : row)));

  const save = async () => {
    const values = Object.fromEntries(rows.filter((r) => r.name.trim()).map((r) => [r.name.trim(), r.value.trim()]));
    const parts = {
      command: isProgram ? command.trim() : "",
      url: isProgram ? "" : url.trim(),
      env: isProgram ? values : {},
      headers: isProgram ? {} : values,
    };
    setBusy(true);
    setProblem("");
    try {
      if (server) await onChange(parts);
      else await onAdd(pasting ? text : JSON.stringify({ mcpServers: { [name.trim()]: parts } }));
    } catch (err) {
      setProblem(err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  };

  return (
    <form
      className="mcp-form"
      aria-label={server ? `Change ${server.name}` : "Add a server"}
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <strong>{server ? `Change ${server.name}` : "Add a server"}</strong>
      {!server && (
        <Choice
          label="How to add it"
          options={[
            ["paste", "Paste from a guide"],
            ["fill", "Fill in a form"],
          ]}
          value={pasting ? "paste" : "fill"}
          onChange={(value) => setPasting(value === "paste")}
        />
      )}
      {pasting ? (
        <Field label="Text from the guide of the server" hint="Look there for a part that starts with mcpServers.">
          <textarea
            autoFocus
            className="input-line mono"
            rows={9}
            spellCheck={false}
            placeholder={EXAMPLE}
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
        </Field>
      ) : (
        <>
          {!server && (
            <Field label="Name" hint="Short, for example files. The names of its tools start with it.">
              <input autoFocus className="input-line" value={name} onChange={(e) => setName(e.target.value)} />
            </Field>
          )}
          <Choice
            label="What it is"
            options={[
              ["program", "A program on this computer"],
              ["address", "An address"],
            ]}
            value={kind}
            onChange={setKind}
          />
          {isProgram ? (
            <Field label="Command" hint="The whole line, as you would type it in a terminal.">
              <input
                className="input-line mono"
                spellCheck={false}
                placeholder="npx -y @modelcontextprotocol/server-filesystem /home/you/Documents"
                value={command}
                onChange={(e) => setCommand(e.target.value)}
              />
            </Field>
          ) : (
            <Field label="Address">
              <input
                className="input-line mono"
                spellCheck={false}
                placeholder="https://example.com/mcp"
                value={url}
                onChange={(e) => setUrl(e.target.value)}
              />
            </Field>
          )}
          <div className="field" role="group" aria-label="Keys">
            <strong>{isProgram ? "Keys and settings it needs" : "Headers it needs, such as a key"}</strong>
            {rows.map((row, index) => (
              <div key={index} className="field-row">
                <input
                  className="input-line mono"
                  aria-label={`Name ${index + 1}`}
                  spellCheck={false}
                  placeholder={isProgram ? "API_KEY" : "Authorization"}
                  value={row.name}
                  onChange={(e) => setRow(index, { name: e.target.value, saved: false })}
                />
                <input
                  type="password"
                  autoComplete="off"
                  className="input-line mono"
                  aria-label={`Value ${index + 1}`}
                  placeholder={row.saved ? "Saved. Type to replace it" : isProgram ? "" : "Bearer …"}
                  value={row.value}
                  onChange={(e) => setRow(index, { value: e.target.value })}
                />
                <button
                  type="button"
                  className="ghost-btn"
                  aria-label={`Remove line ${index + 1}`}
                  onClick={() => setRows(rows.filter((_, i) => i !== index))}
                >
                  <X size={14} />
                </button>
              </div>
            ))}
            <div>
              <button
                type="button"
                className="btn small"
                onClick={() => setRows([...rows, { name: "", value: "", saved: false }])}
              >
                <Plus size={13} />
                Another line
              </button>
            </div>
            <small>Saved in a file that only you can read. The app never shows the values again.</small>
          </div>
        </>
      )}
      {problem && (
        <p className="error-text" role="alert">
          {problem}
        </p>
      )}
      <div className="field-row">
        <button type="submit" className="btn primary" disabled={busy || !ready}>
          {server ? "Save" : "Add"}
        </button>
        <button type="button" className="btn plain" onClick={onClose}>
          Cancel
        </button>
        {!server && <span className="muted">Nothing starts until you switch it on.</span>}
      </div>
    </form>
  );
}
