import { useState } from "react";
import { ChevronDown, ChevronRight, RotateCcw } from "lucide-react";
import type { McpServer } from "../../api/client";
import { DeleteButton } from "../sidebar/SessionRow";

const STATES: Record<McpServer["state"], string> = {
  off: "Off",
  waiting: "Starts when needed",
  starting: "Starting",
  ready: "Ready",
  failed: "Problem",
};
/** From here on, searching is quicker than looking. */
const MANY_TOOLS = 12;

export function tickedTokens(server: McpServer): number {
  return server.tools.reduce((sum, tool) => sum + (tool.ticked ? tool.tokens : 0), 0);
}

function Tools({ server, onTick }: { server: McpServer; onTick: (tools: string[]) => void }) {
  const [filter, setFilter] = useState("");
  const words = filter.toLowerCase().split(/\s+/).filter(Boolean);
  const shown = server.tools.filter((tool) =>
    words.every((word) => `${tool.name} ${tool.description}`.toLowerCase().includes(word)),
  );
  const ticked = server.tools.filter((tool) => tool.ticked).map((tool) => tool.name);
  const some = shown.some((tool) => tool.ticked);
  const names = new Set(shown.map((tool) => tool.name));
  return (
    <>
      <div className="field-row">
        {server.tools.length > MANY_TOOLS ? (
          <input
            type="search"
            className="input-line"
            aria-label={`Find a tool of ${server.name}`}
            placeholder={`Find one of ${server.tools.length} tools`}
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
        ) : (
          <span className="muted grow">Tick what the model may use:</span>
        )}
        <button
          type="button"
          className="btn small"
          disabled={shown.length === 0}
          onClick={() =>
            onTick(some ? ticked.filter((name) => !names.has(name)) : [...ticked, ...shown.map((tool) => tool.name)])
          }
        >
          {some ? "Tick none" : "Tick all"}
        </button>
      </div>
      <ul className="plain-list mcp-tools">
        {shown.map((tool) => (
          <li key={tool.name}>
            <label className="mcp-tool">
              <input
                type="checkbox"
                className="ui-checkbox"
                aria-label={tool.name}
                checked={tool.ticked}
                onChange={() =>
                  onTick(tool.ticked ? ticked.filter((name) => name !== tool.name) : [...ticked, tool.name])
                }
              />
              <span className="mcp-tool-text">
                <span className="mono">{tool.name}</span>
                {tool.description && <small title={tool.description}>{tool.description}</small>}
              </span>
              <span className="muted">{tool.tokens} tokens</span>
            </label>
          </li>
        ))}
      </ul>
      {shown.length === 0 && <p className="hint">No tool matches.</p>}
    </>
  );
}

/** One server: its state, a switch, and when opened its tools, its problems and its last messages. */
export function McpServerItem({
  server,
  open,
  onOpen,
  onSwitch,
  onRestart,
  onTick,
  onEdit,
  onRemove,
}: {
  server: McpServer;
  open: boolean;
  onOpen: () => void;
  onSwitch: () => void;
  onRestart: () => void;
  onTick: (tools: string[]) => void;
  onEdit: () => void;
  onRemove: () => Promise<void>;
}) {
  const { name, state, enabled, tools } = server;
  const missing = server.keys.filter((key) => key.missing).map((key) => key.name);
  const ticked = tools.filter((tool) => tool.ticked).length;
  const tone = state === "ready" ? "ok" : state === "failed" ? "err" : "";
  return (
    <li className="mcp-server" aria-label={name}>
      <div className="field-row">
        <button type="button" className="fold-head" aria-expanded={open} onClick={onOpen}>
          {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
          <strong className="tool-label">{name}</strong>
        </button>
        <span className={`tag ${tone}`} role="status">
          {STATES[state]}
        </span>
        <span className="grow" />
        {tools.length > 0 && (
          <span className="muted">
            {ticked} of {tools.length} tools
          </span>
        )}
        <button
          type="button"
          role="switch"
          aria-checked={enabled}
          aria-label={`Use ${name}`}
          className={`switch ${enabled ? "on" : ""}`}
          onClick={onSwitch}
        />
      </div>
      {open && (
        <div className="mcp-body">
          <p className="mono mcp-what">{server.command || server.url}</p>
          {missing.length > 0 && (
            <div className="field-row">
              <span className="warn-text">It still needs {missing.join(", ")}.</span>
              <button type="button" className="btn small" onClick={onEdit}>
                Fill in
              </button>
            </div>
          )}
          {!enabled && tools.length === 0 && (
            <p className="hint">
              {server.command
                ? "Switch it on to see its tools. The program then runs with your rights, so only use servers you trust."
                : "Switch it on to see its tools. What the model sends to them goes to this address."}
            </p>
          )}
          {state === "starting" && (
            <p className="hint">Starting. The first time can take a minute, because it may have to be downloaded.</p>
          )}
          {state === "failed" && (
            <p className="error-text" role="alert">
              {server.problem}
            </p>
          )}
          {tools.length > 0 && <Tools server={server} onTick={onTick} />}
          {state === "ready" && tools.length === 0 && <p className="hint">This server has no tools to offer.</p>}
          {server.notes.length > 0 && (
            <details open={state === "failed"}>
              <summary>Its last messages</summary>
              <pre className="tool-output">{server.notes.join("\n")}</pre>
            </details>
          )}
          <div className="field-row">
            {enabled && (
              <button type="button" className="btn small" disabled={state === "starting"} onClick={onRestart}>
                <RotateCcw size={13} />
                {state === "waiting" ? "Start now" : "Start again"}
              </button>
            )}
            <button type="button" className="btn small" onClick={onEdit}>
              Change
            </button>
            <span className="grow" />
            <DeleteButton what={name} onDelete={onRemove} />
          </div>
        </div>
      )}
    </li>
  );
}
