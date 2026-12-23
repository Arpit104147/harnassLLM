import { type KeyboardEvent, useEffect, useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  Eye,
  EyeOff,
  File,
  FilePlus,
  Folder,
  FolderPlus,
  MoreHorizontal,
  Search,
} from "lucide-react";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { RowMenu } from "../../components/RowMenu";
import { Select } from "../../components/Select";
import { type Editor, type FolderEntry, docName, isDirty, within } from "../../state/useEditor";
import type { Schema } from "../../api/client";
import { useStored } from "../models/load/useStored";
import { normalizeWorkspacePath, workspaceDisplayName } from "../../utils/workspace";
import "./editor.css";

type Ask =
  | { kind: "file" | "folder"; in: string }
  | { kind: "rename"; path: string }
  | { kind: "delete"; path: string; folder: boolean; files: number; permanent: boolean };

const parentOf = (path: string) => path.slice(0, Math.max(0, path.lastIndexOf("/")));
const join = (folder: string, name: string) => (folder ? `${folder}/${name}` : name);
const message = (err: unknown) => (err instanceof Error ? err.message : String(err));

function NameDialog({
  title,
  initial = "",
  action,
  onSubmit,
  onClose,
}: {
  title: string;
  initial?: string;
  action: string;
  onSubmit: (name: string) => Promise<void>;
  onClose: () => void;
}) {
  const [name, setName] = useState(initial);
  const [error, setError] = useState("");
  return (
    <Dialog title={title} size="small" onClose={onClose}>
      <form
        className="dialog-body"
        onSubmit={(e) => {
          e.preventDefault();
          if (!name.trim()) return;
          setError("");
          onSubmit(name.trim()).then(onClose, (err) => setError(message(err)));
        }}
      >
        <Field label="Name" hint={error && <span className="error-text">{error}</span>}>
          <input type="text" className="input-line mono" data-focus value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <div className="field-row">
          <span className="grow" />
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn primary" disabled={!name.trim()}>
            {action}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

/** The side bar of the editor: the project and its files. */
export function EditorNav({
  editor,
  projects,
  onOpenProject,
  onOpenFile,
  onFindFile,
}: {
  editor: Editor;
  projects: string[];
  onOpenProject: () => void;
  onOpenFile: () => void;
  onFindFile: () => void;
}) {
  const { client, project, tree } = editor;
  const [showHidden, setShowHidden] = useStored("editor_hidden");
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [folders, setFolders] = useState<Record<string, Schema["FolderResponse"]>>({});
  const [error, setError] = useState("");
  const [ask, setAsk] = useState<Ask | null>(null);
  const [asking, setAsking] = useState("");

  useEffect(() => {
    setOpen(new Set());
    setFolders({});
  }, [project]);

  const wanted = ["", ...open].join("\n");
  useEffect(() => {
    if (!client || !project || project === ".") return;
    let current = true;
    for (const path of wanted.split("\n")) {
      client.listFolder(project, path, showHidden).then(
        (found) => {
          if (!current) return;
          setFolders((before) => ({ ...before, [path]: found }));
          if (!path) setError("");
        },
        (err) => {
          if (!current) return;
          if (!path) setError(message(err));
          // A folder that is gone closes
          else setOpen((before) => new Set([...before].filter((p) => p !== path)));
        },
      );
    }
    return () => {
      current = false;
    };
  }, [client, project, wanted, showHidden, tree]);

  const toggle = (path: string, to?: boolean) =>
    setOpen((before) => {
      const next = new Set(before);
      if (to ?? !next.has(path)) next.add(path);
      else next.delete(path);
      return next;
    });

  const askDelete = async (path: string) => {
    try {
      const info = await client!.deleteInfo(project, path);
      setAsking("");
      setAsk({ kind: "delete", path, folder: info.folder, files: info.files ?? 0, permanent: false });
    } catch (err) {
      setError(message(err));
    }
  };

  const doDelete = async (what: Extract<Ask, { kind: "delete" }>) => {
    try {
      await client!.deleteFile(project, what.path, what.files, what.permanent);
      setAsk(null);
      editor.deleted(what.path);
    } catch (err) {
      // No trash for it: ask once more, and say that it cannot be undone
      if ((err as { status?: number }).status === 501) setAsk({ ...what, permanent: true });
      else setAsking(message(err));
    }
  };

  const actions = (entry: FolderEntry) => [
    ...(entry.folder && !entry.outside
      ? [
          { label: "New file…", run: () => setAsk({ kind: "file" as const, in: entry.path }) },
          { label: "New folder…", run: () => setAsk({ kind: "folder" as const, in: entry.path }) },
        ]
      : []),
    { label: "Rename…", run: () => setAsk({ kind: "rename", path: entry.path }) },
    { label: "Delete…", run: () => void askDelete(entry.path) },
  ];

  const onKeys = (e: KeyboardEvent<HTMLElement>) => {
    const row = (e.target as HTMLElement).closest<HTMLElement>(".tree-open");
    if (!row) return;
    const rows = [...e.currentTarget.querySelectorAll<HTMLElement>(".tree-open")];
    const at = rows.indexOf(row);
    const path = row.dataset.path!;
    const folder = row.hasAttribute("aria-expanded");
    if (e.key === "ArrowDown") rows[at + 1]?.focus();
    else if (e.key === "ArrowUp") rows[at - 1]?.focus();
    else if (e.key === "ArrowRight" && folder) toggle(path, true);
    else if (e.key === "ArrowLeft") {
      if (folder && open.has(path)) toggle(path, false);
      else rows.find((r) => r.dataset.path === parentOf(path))?.focus();
    } else if (e.key === "F2") setAsk({ kind: "rename", path });
    else if (e.key === "Delete") void askDelete(path);
    else return;
    e.preventDefault();
  };

  const list = (path: string, depth: number) => {
    const found = folders[path];
    if (!found) return null;
    return (
      <ul>
        {found.entries.map((entry) => {
          const isOpen = entry.folder && open.has(entry.path);
          const dirty = editor.docs.some((d) => d.path === entry.path && isDirty(d));
          return (
            <li key={entry.path}>
              <div className={`tree-row ${editor.active?.path === entry.path ? "active" : ""}`}>
                <button
                  type="button"
                  className="tree-open"
                  data-path={entry.path}
                  style={{ paddingLeft: 6 + depth * 12 }}
                  aria-expanded={entry.folder ? isOpen : undefined}
                  aria-current={editor.active?.path === entry.path ? "true" : undefined}
                  aria-disabled={entry.outside || undefined}
                  title={entry.outside ? "A link that leads out of the project" : entry.path}
                  onClick={() => {
                    if (entry.outside) return;
                    if (entry.folder) toggle(entry.path);
                    else {
                      editor.open(entry.path);
                      onOpenFile();
                    }
                  }}
                >
                  {entry.folder ? (
                    isOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />
                  ) : (
                    <File size={13} />
                  )}
                  <span>{entry.name}</span>
                  {dirty && <i className="unsaved-dot" role="img" aria-label="Not saved" />}
                </button>
                <RowMenu label={`Actions for ${entry.name}`} icon={<MoreHorizontal size={14} />} actions={actions(entry)} />
              </div>
              {isOpen && list(entry.path, depth + 1)}
            </li>
          );
        })}
        {(found.more ?? 0) > 0 && <li className="list-empty">{found.more} more are not listed.</li>}
      </ul>
    );
  };

  const all = [...new Set([project, ...projects].map(normalizeWorkspacePath).filter((p) => p && p !== "."))];

  return (
    <div className="editor-nav">
      <div className="editor-project">
        <Select
          label="Project"
          value={project}
          options={all.map((p) => [p, workspaceDisplayName(p)])}
          onChange={editor.chooseProject}
        />
        <button type="button" className="ghost-btn" aria-label="Open a project" title="Open a project" onClick={onOpenProject}>
          <FolderPlus size={15} />
        </button>
      </div>
      <div className="editor-tools">
        <button type="button" className="btn" onClick={onFindFile} title="Find a file (Ctrl+P)">
          <Search size={14} />
          Find a file
        </button>
        <span className="grow" />
        <button type="button" className="ghost-btn" aria-label="New file" title="New file" onClick={() => setAsk({ kind: "file", in: "" })}>
          <FilePlus size={15} />
        </button>
        <button type="button" className="ghost-btn" aria-label="New folder" title="New folder" onClick={() => setAsk({ kind: "folder", in: "" })}>
          <Folder size={15} />
        </button>
        <button
          type="button"
          className="ghost-btn"
          aria-label="Show hidden folders"
          title="Show hidden folders such as .git and node_modules"
          aria-pressed={showHidden}
          onClick={() => setShowHidden(!showHidden)}
        >
          {showHidden ? <Eye size={15} /> : <EyeOff size={15} />}
        </button>
      </div>
      {error && <p className="list-empty" role="alert">{error}</p>}
      <nav className="file-tree" aria-label="Files" onKeyDown={onKeys}>
        {list("", 0)}
      </nav>

      {(ask?.kind === "file" || ask?.kind === "folder") && (
        <NameDialog
          title={`${ask.kind === "file" ? "New file" : "New folder"}${ask.in ? ` in ${ask.in}` : ""}`}
          action="Create"
          onClose={() => setAsk(null)}
          onSubmit={async (name) => {
            const made = await client!.newFile(project, join(ask.in, name), ask.kind === "folder");
            if (ask.in) toggle(ask.in, true);
            if (!made.folder) {
              editor.open(made.path);
              onOpenFile();
            }
            editor.treeChanged();
          }}
        />
      )}
      {ask?.kind === "rename" && (
        <NameDialog
          title={`Rename ${docName(ask.path)}`}
          initial={docName(ask.path)}
          action="Rename"
          onClose={() => setAsk(null)}
          onSubmit={async (name) => {
            const to = join(parentOf(ask.path), name);
            if (to === ask.path) return;
            await client!.renameFile(project, ask.path, to);
            setOpen((before) => new Set([...before].map((p) => (within(p, ask.path) ? to + p.slice(ask.path.length) : p))));
            editor.renamed(ask.path, to);
          }}
        />
      )}
      {ask?.kind === "delete" && (
        <Dialog title={`Delete ${docName(ask.path)}?`} size="small" onClose={() => setAsk(null)}>
          <div className="dialog-body">
            <p>
              {ask.folder
                ? ask.files
                  ? `The folder ${ask.path} holds ${ask.files === 1 ? "1 file" : `${ask.files.toLocaleString()} files`}.`
                  : `The folder ${ask.path} holds no files.`
                : `The file ${ask.path} is deleted.`}{" "}
              {ask.permanent
                ? "There is no trash for it here, so this cannot be undone."
                : "It goes to the trash if this computer has one for it."}
            </p>
            {editor.docs.some((d) => within(d.path, ask.path) && isDirty(d)) && (
              <p className="error-text">Changes that are not saved are lost.</p>
            )}
            {asking && <p className="error-text" role="alert">{asking}</p>}
            <div className="field-row">
              <span className="grow" />
              <button type="button" className="btn" data-focus onClick={() => setAsk(null)}>
                Cancel
              </button>
              <button type="button" className="btn primary" onClick={() => void doDelete(ask)}>
                {ask.permanent ? "Delete for good" : "Delete"}
              </button>
            </div>
          </div>
        </Dialog>
      )}
    </div>
  );
}
