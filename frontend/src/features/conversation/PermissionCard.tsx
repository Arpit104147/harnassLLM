import { useState } from "react";
import { Blocks, FileLock2, FilePen, FileText, Globe, SquareTerminal } from "lucide-react";
import type { ApprovalScope, PermissionPrompt } from "../../api/client";
import { readDiff } from "../../utils/describe";
import { DiffView } from "./DiffView";

function shortPath(path: string, project: string): string {
  return path.startsWith(`${project}/`) ? path.slice(project.length + 1) : path;
}

/** Asks before the model edits a file, runs a command, opens something protected or uses an extra tool. */
export function PermissionCard({
  prompt,
  project,
  onResolve,
}: {
  prompt: PermissionPrompt;
  project: string;
  onResolve: (scope: ApprovalScope, note?: string) => void;
}) {
  const [explaining, setExplaining] = useState(false);
  const [note, setNote] = useState("");
  const target = shortPath(prompt.target, project);
  const diff = prompt.diff_preview ? readDiff(prompt.diff_preview) : null;
  const sensitive = prompt.risk_level === "sensitive";
  const elevated = prompt.risk_level === "elevated";
  /** Python for data files, on a system where the app cannot wall it in */
  const unwalled = prompt.risk_level === "unwalled";
  const onceOnly = elevated || unwalled || (sensitive && prompt.action === "fs_edit");
  const sessionLabel = {
    fs_edit: "Allow this file in session",
    fs_read: "Allow this file in session",
    cmd_exec: "Allow this command in session",
    mcp_tool: "Allow this tool in session",
    network: "Allow in this session",
  }[prompt.action];
  const alwaysHint = {
    fs_edit: "Only this file. Settings, Permissions takes it back",
    fs_read: "Only this file. Settings, Permissions takes it back",
    cmd_exec: "Only this exact command. Settings, Permissions takes it back",
    mcp_tool: "Only this tool. Settings, Permissions takes it back",
    network: undefined,
  }[prompt.action];
  const [server, tool] = prompt.target.split("/", 2);
  const given = Object.entries(prompt.arguments ?? {});
  const [Icon, title] = {
    fs_edit: [FilePen, `Edit ${target}?`] as const,
    fs_read: [sensitive ? FileLock2 : FileText, `Read ${target}?`] as const,
    cmd_exec: [
      SquareTerminal,
      elevated ? "Install or change system packages?" : unwalled ? "Run this Python code?" : "Run this command?",
    ] as const,
    network: [Globe, "Use the web?"] as const,
    mcp_tool: [Blocks, `Use ${tool} from ${server}?`] as const,
  }[prompt.action];
  const reason = prompt.action === "cmd_exec" && sensitive
    ? prompt.summary.match(/\(([^()]*(?:`[^`]*`[^()]*)*)\)$/)?.[1]
    : undefined;

  return (
    <div className="permission-card" role="dialog" aria-label="Permission Required">
      <div className="permission-head">
        <Icon size={16} />
        <strong>{title}</strong>
        <span className="grow" />
        {diff && (
          <>
            <span className="diff-count add">+{diff.added}</span>
            <span className="diff-count del">−{diff.removed}</span>
          </>
        )}
      </div>
      {prompt.action === "cmd_exec" && <pre className="permission-command">{prompt.target}</pre>}
      {given.length > 0 && (
        <dl className="permission-command permission-arguments">
          {given.map(([name, value]) => (
            <div key={name}>
              <dt>{name}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
      )}
      {prompt.action === "mcp_tool" && (
        <p className="hint permission-note">This tool belongs to another program. The app cannot check what it does.</p>
      )}
      {(sensitive || elevated || unwalled || prompt.risk_level === "outside_workspace") && (
        <p className="permission-warning">
          {elevated
            ? "Your system will ask for your password in its own window."
            : unwalled
            ? "The model wrote it for your data files. On this computer it could also read or change your other files."
            : reason ??
              (sensitive
                ? "This file can hold passwords or keys."
                : "This is outside the project folder.")}
        </p>
      )}
      {prompt.diff_preview && <DiffView diff={prompt.diff_preview} />}
      {explaining ? (
        <form
          className="permission-actions"
          onSubmit={(e) => {
            e.preventDefault();
            onResolve("deny", note.trim() || undefined);
          }}
        >
          <input
            autoFocus
            className="input-line"
            placeholder="What should it do instead?"
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
          <button type="submit" className="btn">
            Deny
          </button>
          <button type="button" className="btn plain" onClick={() => setExplaining(false)}>
            Back
          </button>
        </form>
      ) : (
        <div className="permission-actions">
          <button type="button" className="btn primary" onClick={() => onResolve("once")}>
            {onceOnly ? "Approve once" : "Allow once"}
          </button>
          {!onceOnly && (
            <>
              <button type="button" className="btn" onClick={() => onResolve("session")}>
                {sessionLabel}
              </button>
              <button
                type="button"
                className="btn"
                title={alwaysHint}
                onClick={() => onResolve("always")}
              >
                Always allow
              </button>
            </>
          )}
          <span className="grow" />
          <button type="button" className="btn plain" onClick={() => setExplaining(true)}>
            Deny…
          </button>
        </div>
      )}
    </div>
  );
}
