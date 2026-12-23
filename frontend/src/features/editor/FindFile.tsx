import { useEffect, useState } from "react";
import type { HarnassClient } from "../../api/client";
import { Dialog } from "../../components/Dialog";

/** Open a file by a part of its name. */
export function FindFile({
  client,
  project,
  onOpen,
  onClose,
}: {
  client: HarnassClient;
  project: string;
  onOpen: (path: string) => void;
  onClose: () => void;
}) {
  const [query, setQuery] = useState("");
  const [files, setFiles] = useState<string[]>([]);
  const [at, setAt] = useState(0);

  useEffect(() => {
    let current = true;
    const timer = window.setTimeout(() => {
      client.listWorkspaceFiles(project, query).then(
        (found) => {
          if (!current) return;
          setFiles(found.files ?? []);
          setAt(0);
        },
        () => current && setFiles([]),
      );
    }, 120);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [client, project, query]);

  const take = (path: string) => {
    onClose();
    onOpen(path);
  };

  return (
    <Dialog title="Find a file" hideTitle onClose={onClose}>
      <input
        className="palette-input"
        data-focus
        aria-label="Name of the file"
        placeholder="Name of the file"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        onKeyDown={(e) => {
          const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
          if (step && files.length) setAt((n) => (n + step + files.length) % files.length);
          else if (e.key === "Enter" && files[at]) take(files[at]);
          else return;
          e.preventDefault();
        }}
      />
      <ul className="palette-list find-file" role="listbox" aria-label="Files">
        {files.map((path, i) => (
          <li key={path} role="option" aria-selected={i === at}>
            <button
              type="button"
              className="menu-item"
              aria-selected={i === at}
              tabIndex={-1}
              ref={(el) => {
                if (i === at) el?.scrollIntoView?.({ block: "nearest" });
              }}
              onClick={() => take(path)}
            >
              <span className="menu-label mono">{path}</span>
            </button>
          </li>
        ))}
        {files.length === 0 && <li className="list-empty">Nothing found.</li>}
      </ul>
    </Dialog>
  );
}
