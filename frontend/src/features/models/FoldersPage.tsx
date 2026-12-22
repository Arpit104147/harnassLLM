import { useState } from "react";
import { Folder, RefreshCw } from "lucide-react";
import { pickWorkspaceViaDesktopDialog } from "../../api/client";

/** Where the app looks for models. */
export function FoldersPage({
  folders,
  count,
  onChange,
  onRefresh,
}: {
  folders: string[];
  count: number;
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
    if (folder.trim()) run(onChange([...new Set([...folders, folder.trim()])]).then(() => setPath("")));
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
          {folders.length === 0 && <p>No folder chosen yet.</p>}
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
