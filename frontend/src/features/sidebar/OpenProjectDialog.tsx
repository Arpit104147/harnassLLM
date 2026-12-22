import { useState } from "react";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";

/** Asks for a folder where the system has no folder window, such as in a browser. */
export function OpenProjectDialog({
  onOpen,
  onClose,
}: {
  onOpen: (path: string) => Promise<void>;
  onClose: () => void;
}) {
  const [path, setPath] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <Dialog title="Open a project" size="small" onClose={onClose}>
      <form
        className="dialog-body"
        onSubmit={(e) => {
          e.preventDefault();
          setBusy(true);
          setError("");
          onOpen(path)
            .then(onClose)
            .catch((err) => setError(err instanceof Error ? err.message : String(err)))
            .finally(() => setBusy(false));
        }}
      >
        <Field label="Folder" hint={error && <span className="error-text">{error}</span>}>
          <input
            type="text"
            className="input-line mono"
            data-focus
            placeholder="/home/you/projects/shop"
            value={path}
            onChange={(e) => setPath(e.target.value)}
          />
        </Field>
        <div className="field-row">
          <span className="grow" />
          <button type="submit" className="btn primary" disabled={busy || !path.trim()}>
            Open
          </button>
        </div>
      </form>
    </Dialog>
  );
}
