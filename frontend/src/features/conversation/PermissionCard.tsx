import { useState } from "react";
import { FileLock2, FilePen, FileText, Globe, SquareTerminal } from "lucide-react";
import type { ApprovalScope, PermissionPrompt } from "../../api/client";
import { readDiff } from "../../utils/describe";
import { DiffView } from "./DiffView";

function shortPath(path: string, project: string): string {
  return path.startsWith(`${project}/`) ? path.slice(project.length + 1) : path;
}

/** Asks before the model edits a file, runs a command or opens something protected. */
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
  const [Icon, title] = {
    fs_edit: [FilePen, `Edit ${target}?`] as const,
    fs_read: [sensitive ? FileLock2 : FileText, `Read ${target}?`] as const,
    cmd_exec: [SquareTerminal, "Run this command?"] as const,
    network: [Globe, "Use the web?"] as const,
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
      {(sensitive || prompt.risk_level === "outside_workspace") && (
        <p className="permission-warning">
          {reason ??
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
            Allow once
          </button>
          <button type="button" className="btn" onClick={() => onResolve("session")}>
            Allow in this session
          </button>
          <button type="button" className="btn" onClick={() => onResolve("always")}>
            Always allow
          </button>
          <span className="grow" />
          <button type="button" className="btn plain" onClick={() => setExplaining(true)}>
            Deny…
          </button>
        </div>
      )}
    </div>
  );
}
