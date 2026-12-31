import { useEffect, useState } from "react";
import type { BackPreview } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import type { ListedTask } from "../../state/useJob";

const NAMES = 8;
const message = (err: unknown) => (err instanceof Error ? err.message : String(err));

function Files({ title, names }: { title: string; names: string[] }) {
  if (names.length === 0) return null;
  return (
    <div>
      <strong>{title}</strong>
      <ul className="file-names">
        {names.slice(0, NAMES).map((name) => (
          <li key={name}>{name}</li>
        ))}
      </ul>
      {names.length > NAMES && <span className="muted">and {names.length - NAMES} more</span>}
    </div>
  );
}

/** The tasks whose work goes with the files. With tasks that wait for others, these need not be the ones below. */
function openAgain(titles: string[]): string {
  if (titles.length < 2) return "This task is open again.";
  const more = titles.length > NAMES ? ` and ${titles.length - NAMES} more` : "";
  return `These tasks are open again: ${titles.slice(0, NAMES).map((title) => `“${title}”`).join(", ")}${more}.`;
}

/** Shows which files change before the project goes back to where a task began. */
export function GoBackDialog({
  task,
  preview,
  onGoBack,
  onClose,
}: {
  task: ListedTask;
  preview: (taskId: string) => Promise<BackPreview>;
  onGoBack: (taskId: string) => Promise<void>;
  onClose: () => void;
}) {
  const [found, setFound] = useState<BackPreview | null>(null);
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let gone = false;
    preview(task.id)
      .then((next) => !gone && setFound(next))
      .catch((err) => !gone && setProblem(message(err)));
    return () => {
      gone = true;
    };
  }, [task.id, preview]);

  const goBack = () => {
    setBusy(true);
    setProblem("");
    onGoBack(task.id)
      .then(onClose)
      .catch((err) => {
        setProblem(message(err));
        setBusy(false);
      });
  };
  const nothing = found && found.restores.length + found.deletes.length === 0;
  return (
    <Dialog title="Go back to before this task?" size="small" onClose={onClose}>
      <div className="dialog-body go-back">
        <p>
          The files become what they were before “{task.title}” began.
        </p>
        {found ? (
          <>
            <p>{openAgain(found.opens ?? [])}</p>
            <Files title="These files change back" names={found.restores} />
            <Files title="These files disappear" names={found.deletes} />
            {nothing && <p>No file has changed since then.</p>}
            {found.note && <p className="hint">{found.note}</p>}
            {!nothing && (
              <p className="hint">
                {/* Without Git, only edits of the app are taken back */}
                {task.save_point?.kind === "git" && "Files that you made since then are removed too. "}
                You can undo this.
              </p>
            )}
          </>
        ) : (
          !problem && (
            <div className="field-row muted" role="status">
              <span className="spinner" aria-hidden="true" />
              Comparing the files
            </div>
          )
        )}
        {problem && (
          <p className="error-text" role="alert">
            {problem}
          </p>
        )}
      </div>
      <footer className="dialog-foot">
        <span className="grow" />
        <button type="button" className="btn plain" data-focus onClick={onClose}>
          Cancel
        </button>
        <button type="button" className="btn primary" disabled={!found || busy} onClick={goBack}>
          Go back
        </button>
      </footer>
    </Dialog>
  );
}
