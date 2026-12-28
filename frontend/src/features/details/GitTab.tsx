import { useCallback, useEffect, useRef, useState } from "react";
import { GitBranch, GitCommit, Minus, Plus, RefreshCw, Undo2 } from "lucide-react";
import type { GitBranchInfo, GitLogEntry, GitStatusResponse } from "../../api/v049";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import type { Harness } from "../../state/useHarness";
import { emptied } from "../../utils/typedOn";
import { DiffView } from "../conversation/DiffView";

export function GitTab({ h }: { h: Harness }) {
  const ws = h.activeSession?.workspace_root || h.project;
  const [status, setStatus] = useState<GitStatusResponse | null>(null);
  const [branches, setBranches] = useState<GitBranchInfo[]>([]);
  const [log, setLog] = useState<GitLogEntry[]>([]);
  const [shown, setShown] = useState<{ path: string; staged: boolean; diff: string } | null>(null);
  const asked = useRef(0);
  const [commitMsg, setCommitMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const [discardPath, setDiscardPath] = useState<string | null>(null);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    if (!h.client || !ws) return;
    try {
      const [st, br, lg] = await Promise.all([
        h.client.gitStatus(ws),
        h.client.gitBranches(ws),
        h.client.gitLog(ws, 12),
      ]);
      setStatus(st);
      setBranches(br);
      setLog(lg);
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [h.client, ws]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const showDiff = async (path: string, staged: boolean) => {
    if (!h.client || !ws) return;
    const mine = (asked.current += 1);
    try {
      const { diff } = await h.client.gitDiff(ws, path, staged);
      if (mine === asked.current) setShown({ path, staged, diff }); // not a slow answer for the file before
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  if (!status?.is_repo) {
    return (
      <div className="v049-git-empty">
        <p className="hint">This project folder is not a Git repository yet.</p>
        {error && <p className="error-text">{error}</p>}
      </div>
    );
  }

  const staged = status.files.filter((f) => f.staged);
  const unstaged = status.files.filter((f) => f.unstaged || f.untracked);

  return (
    <div className="v049-git-tab">
      <div className="field-row">
        <GitBranch size={14} />
        <select
          className="input-line ui-select"
          aria-label="Git branch"
          value={status.branch}
          disabled={busy}
          onChange={(e) => void act(() => h.client!.gitCheckout(ws, e.target.value))}
        >
          {/* No branch at all, or one without a commit */}
          {!branches.some((b) => b.name === status.branch) && <option value={status.branch}>{status.branch}</option>}
          {branches.map((b) => (
            <option key={b.name} value={b.name}>
              {b.name}
            </option>
          ))}
        </select>
        {(status.ahead > 0 || status.behind > 0) && (
          <span className="muted">
            {status.ahead > 0 ? `↑${status.ahead}` : ""} {status.behind > 0 ? `↓${status.behind}` : ""}
          </span>
        )}
        <button type="button" className="ghost-btn" aria-label="Refresh Git status" onClick={() => void refresh()}>
          <RefreshCw size={13} />
        </button>
      </div>

      {error && <p className="error-text">{error}</p>}

      <section aria-label="Staged changes">
        <div className="field-row">
          <strong>Staged ({staged.length})</strong>
          <span className="grow" />
          {staged.length > 0 && (
            <button type="button" className="ghost-btn" disabled={busy} onClick={() => void act(() => h.client!.gitUnstage(ws, []))}>
              Unstage all
            </button>
          )}
        </div>
        {staged.map((f) => (
          <div key={`s-${f.path}`} className="list-row">
            <span className="tag">{f.status}</span>
            <button type="button" className="link-btn list-row-text" onClick={() => void showDiff(f.path, true)}>
              {f.path}
            </button>
            <button type="button" className="ghost-btn" aria-label={`Unstage ${f.path}`} onClick={() => void act(() => h.client!.gitUnstage(ws, [f.path]))}>
              <Minus size={13} />
            </button>
          </div>
        ))}
      </section>

      <section aria-label="Changes">
        <div className="field-row">
          <strong>Changes ({unstaged.length})</strong>
          <span className="grow" />
          {unstaged.length > 0 && (
            <button type="button" className="ghost-btn" disabled={busy} onClick={() => void act(() => h.client!.gitStage(ws, []))}>
              Stage all
            </button>
          )}
        </div>
        {unstaged.length === 0 && <p className="muted">Working tree clean.</p>}
        {unstaged.map((f) => (
          <div key={`u-${f.path}`} className="list-row">
            <span className="tag">{f.status}</span>
            <button type="button" className="link-btn list-row-text" onClick={() => void showDiff(f.path, false)}>
              {f.path}
            </button>
            <button type="button" className="ghost-btn" aria-label={`Stage ${f.path}`} onClick={() => void act(() => h.client!.gitStage(ws, [f.path]))}>
              <Plus size={13} />
            </button>
            <button
              type="button"
              className="ghost-btn"
              aria-label={`Discard ${f.path}`}
              onClick={() => setDiscardPath(f.path)}
            >
              <Undo2 size={13} />
            </button>
          </div>
        ))}
      </section>

      <div className="v049-git-commit">
        <input
          type="text"
          className="input-line"
          placeholder="Commit message…"
          aria-label="Commit message"
          value={commitMsg}
          onChange={(e) => setCommitMsg(e.target.value)}
        />
        <button
          type="button"
          className="btn small primary"
          disabled={busy || staged.length === 0 || !commitMsg.trim()}
          onClick={() =>
            void act(async () => {
              await h.client!.gitCommit(ws, commitMsg.trim());
              setCommitMsg(emptied(commitMsg));
              setShown(null);
            })
          }
        >
          <GitCommit size={13} /> Commit
        </button>
      </div>

      {shown?.diff && (
        <section className="v049-git-diff" aria-label={`Diff for ${shown.path}`}>
          <div className="field-row">
            <strong>{shown.path}</strong>
            <span className="muted">{shown.staged ? "(staged)" : "(working)"}</span>
          </div>
          <DiffView diff={shown.diff} />
        </section>
      )}

      {log.length > 0 && (
        <section aria-label="Recent commits">
          <strong>Recent commits</strong>
          <ul className="plain-list v049-git-log">
            {log.map((c) => (
              <li key={c.hash}>
                <code>{c.short_hash}</code> <span>{c.subject}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
      {discardPath && (
        <ConfirmDialog
          title="Discard changes"
          message={`Discard local changes to ${discardPath}? This cannot be undone.`}
          confirmLabel="Discard"
          danger
          onConfirm={() => {
            const target = discardPath;
            setDiscardPath(null);
            void act(() => h.client!.gitDiscard(ws, [target]));
          }}
          onCancel={() => setDiscardPath(null)}
        />
      )}
    </div>
  );
}
