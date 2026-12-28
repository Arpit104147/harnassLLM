import { useState } from "react";
import { Folder, FolderDown, RefreshCw } from "lucide-react";
import { pickWorkspaceViaDesktopDialog } from "../../api/client";
import { emptied } from "../../utils/typedOn";

/** Where new models are saved. */
function DownloadFolder({
  folder,
  own,
  onChange,
}: {
  folder: string;
  /** It is the app's own folder, not one that somebody chose */
  own: boolean;
  onChange: (folder: string) => Promise<void>;
}) {
  const [path, setPath] = useState<string | null>(null);
  const [problem, setProblem] = useState("");
  const save = (next: string) => {
    setProblem("");
    void onChange(next).then(
      () => setPath(null),
      (err) => setProblem(err instanceof Error ? err.message : String(err)),
    );
  };
  return (
    <div className="cards">
      <div className="card">
        <FolderDown size={18} />
        <span className="card-text">
          <strong>Downloads are saved here</strong>
          <span className="path">{folder}</span>
        </span>
        {!own && (
          <button type="button" className="btn small" onClick={() => save("")}>
            Use the app&apos;s own folder
          </button>
        )}
        <button
          type="button"
          className="btn small"
          aria-expanded={path !== null}
          onClick={() => setPath(path === null ? folder : null)}
        >
          Change
        </button>
      </div>
      {path !== null && (
        <form
          className="field-row"
          onSubmit={(e) => {
            e.preventDefault();
            save(path);
          }}
        >
          <input
            className="input-line mono"
            aria-label="Folder for downloads"
            value={path}
            autoFocus
            onChange={(e) => setPath(e.target.value)}
          />
          {Boolean(window.__TAURI_INTERNALS__) && (
            <button
              type="button"
              className="btn"
              onClick={() => void pickWorkspaceViaDesktopDialog().then((f) => f && setPath(f))}
            >
              Choose
            </button>
          )}
          <button type="submit" className="btn primary" disabled={!path.trim()}>
            Save
          </button>
        </form>
      )}
      {problem && (
        <p className="error-text" role="alert">
          {problem}
        </p>
      )}
    </div>
  );
}

/** Where the app looks for models. */
export function FoldersPage({
  folders,
  downloadFolder,
  ownFolder,
  count,
  onChange,
  onChangeDownloads,
  onRefresh,
}: {
  folders: string[];
  downloadFolder: string;
  ownFolder: boolean;
  count: number;
  onChangeDownloads: (folder: string) => Promise<void>;
  onChange: (folders: string[]) => Promise<void>;
  onRefresh: () => Promise<void>;
}) {
  const [path, setPath] = useState("");
  const [busy, setBusy] = useState(false);
  const run = (work: Promise<void>) => {
    setBusy(true);
    void work.finally(() => setBusy(false));
  };
  const add = (folder: string) => {
    if (folder.trim()) run(onChange([...new Set([...folders, folder.trim()])]).then(() => setPath(emptied(folder))));
  };
  return (
    <>
      <header className="topbar">
        <h1>Model folders</h1>
        <span className="muted">{count === 1 ? "1 model found" : `${count} models found`}</span>
        <span className="grow" />
        <button type="button" className="btn" disabled={busy} onClick={() => run(onRefresh())}>
          <RefreshCw size={14} />
          Look again
        </button>
      </header>
      <div className="models-page">
        <DownloadFolder folder={downloadFolder} own={ownFolder} onChange={onChangeDownloads} />
        <p className="hint">
          The app finds every GGUF model in these folders and the folders inside them. It only reads
          them: nothing is moved, changed or deleted.
        </p>
        <div className="cards">
          {folders.map((folder) => (
            <div key={folder} className="card">
              <Folder size={18} />
              <span className="card-text path">{folder}</span>
              <button
                type="button"
                className="btn small"
                aria-label={`Stop looking in ${folder}`}
                disabled={busy}
                onClick={() => run(onChange(folders.filter((f) => f !== folder)))}
              >
                Remove from list
              </button>
            </div>
          ))}
          {folders.length === 0 && <p>No other folder chosen yet.</p>}
        </div>
        <form
          className="field-row"
          onSubmit={(e) => {
            e.preventDefault();
            add(path);
          }}
        >
          <input
            className="input-line mono"
            aria-label="Folder with models"
            placeholder="/home/you/models"
            value={path}
            onChange={(e) => setPath(e.target.value)}
          />
          {Boolean(window.__TAURI_INTERNALS__) && (
            <button
              type="button"
              className="btn"
              onClick={() => void pickWorkspaceViaDesktopDialog().then((f) => f && add(f))}
            >
              Choose
            </button>
          )}
          <button type="submit" className="btn primary" disabled={busy || !path.trim()}>
            Add folder
          </button>
        </form>
      </div>
    </>
  );
}
