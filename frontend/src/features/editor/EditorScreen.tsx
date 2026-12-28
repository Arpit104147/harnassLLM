import { type Ref, useEffect, useImperativeHandle, useRef, useState } from "react";
import { Save, X } from "lucide-react";
import { type Doc, type Editor, docName, isDirty } from "../../state/useEditor";
import { CloseQuestion } from "./CloseQuestion";
import { CodeField, type CodeFieldApi } from "./CodeField";
import { languageOf } from "./languages";
import { SearchBar, type SearchBarApi, type Search } from "./SearchBar";
import "./editor.css";

interface StatusApi {
  move: (line: number, column: number) => void;
}

/** The thin line at the bottom. It has its own state, so that moving the cursor draws only it. */
function StatusLine({ doc, apiRef }: { doc: Doc; apiRef: Ref<StatusApi> }) {
  const [at, setAt] = useState<[number, number]>([1, 1]);
  useImperativeHandle(apiRef, () => ({ move: (line, column) => setAt([line, column]) }), []);
  const unusual = { "utf-8": "", "utf-8-sig": "UTF-8 with mark", cp1252: "Windows-1252", "latin-1": "Latin-1" }[
    doc.encoding
  ] ?? doc.encoding;
  const endings = { crlf: "Windows line endings", mixed: "Mixed line endings", lf: "" }[doc.lineEnding];
  return (
    <footer className="editor-status">
      <span>
        Line {at[0]}, column {at[1]}
      </span>
      <span>{languageOf(doc.path).name}</span>
      {endings && <span>{endings}</span>}
      {unusual && <span>{unusual}</span>}
      {!doc.writable && <span>Read only</span>}
    </footer>
  );
}

export interface EditorScreenApi {
  /** Put the cursor into the file in front */
  focus: () => void;
}

export function EditorScreen({
  editor,
  visible,
  onFindFile,
  apiRef,
}: {
  editor: Editor;
  visible: boolean;
  onFindFile: () => void;
  apiRef?: Ref<EditorScreenApi>;
}) {
  const { docs, active } = editor;
  const fields = useRef(new Map<Doc, CodeFieldApi>());
  const front = useRef<CodeFieldApi | null>(null);
  const status = useRef<StatusApi | null>(null);
  const search = useRef<SearchBarApi | null>(null);
  const [bar, setBar] = useState<{ kind: Search; initial: string } | null>(null);
  const [closing, setClosing] = useState<Doc | null>(null);
  front.current = active ? (fields.current.get(active) ?? null) : null;

  // A file that was just chosen may still be read, so the focus waits for its field
  const [wanted, setWanted] = useState(0);
  const focused = useRef(0);
  useImperativeHandle(apiRef, () => ({ focus: () => setWanted((n) => n + 1) }), []);
  useEffect(() => {
    if (wanted === focused.current || !front.current) return;
    focused.current = wanted;
    window.setTimeout(() => front.current?.focus());
  });

  const closeBar = () => {
    setBar(null);
    front.current?.focus();
  };
  const openBar = (kind: Search) => {
    if (!front.current) return;
    const [from, to] = front.current.selection();
    const chosen = front.current.value().slice(from, to);
    if (bar?.kind === kind) search.current?.focus();
    else setBar({ kind, initial: chosen.includes("\n") ? "" : chosen });
  };

  useEffect(() => {
    if (!visible) return;
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey) return;
      const key = e.key.toLowerCase();
      if (!["s", "f", "h", "g", "p"].includes(key)) return;
      // Not the page's own search or print window
      e.preventDefault();
      if (document.querySelector("dialog[open]")) return;
      if (key === "s") {
        if (active) void editor.save(active);
      } else if (key === "p") onFindFile();
      else openBar(key === "f" ? "find" : key === "h" ? "replace" : "line");
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const close = (doc: Doc) => {
    if (isDirty(doc)) setClosing(doc);
    else editor.close(doc);
  };

  return (
    <div className="editor">
      <div className="editor-bar">
        <div className="editor-tabs" role="tablist" aria-label="Open files">
          {docs.map((doc) => {
            const docKey = `${doc.project}::${doc.path}`;
            return (
            <div key={docKey} className={`editor-tab ${doc === active ? "active" : ""}`}>
              <button
                type="button"
                role="tab"
                aria-selected={doc === active}
                title={doc.path}
                onClick={() => editor.show(doc.path)}
                onAuxClick={(e) => e.button === 1 && close(doc)}
              >
                {docName(doc.path)}
                {isDirty(doc) && <i className="unsaved-dot" role="img" aria-label="Not saved" />}
              </button>
              <button type="button" className="tab-close" aria-label={`Close ${docName(doc.path)}`} onClick={() => close(doc)}>
                <X size={13} />
              </button>
            </div>
            );
          })}
        </div>
        {active?.kind === "text" && (
          <button
            type="button"
            className="btn"
            title="Save (Ctrl+S)"
            disabled={!isDirty(active) || !active.writable || Boolean(active.conflict)}
            onClick={() => void editor.save(active).then(() => front.current?.focus())}
          >
            <Save size={14} />
            Save
          </button>
        )}
      </div>

      {editor.storageFull && (
        <p className="editor-note" role="alert">
          The unsaved text is too large to keep over a reload. Save your files.
        </p>
      )}
      {active?.conflict && (
        <div className="editor-note" role="alert">
          <span>
            {active.conflict === "deleted"
              ? "This file was deleted on disk."
              : "This file was changed on disk, and you have changes that are not saved."}
          </span>
          {active.conflict === "changed" ? (
            <button type="button" className="btn" onClick={() => void editor.loadNew(active)}>
              Load the new one
            </button>
          ) : (
            <button type="button" className="btn" onClick={() => editor.close(active)}>
              Close it
            </button>
          )}
          <button type="button" className="btn" onClick={() => void editor.keepMine(active)}>
            Keep mine
          </button>
        </div>
      )}
      {active?.problem && active.kind === "text" && (
        <div className="editor-note" role="alert">
          <span>{active.problem}</span>
          {active.offerUtf8 && (
            <button type="button" className="btn" onClick={() => void editor.save(active, true)}>
              Save as UTF-8
            </button>
          )}
        </div>
      )}

      {bar && active?.kind === "text" && (
        <SearchBar
          key={`${active.project}::${active.path} ${bar.kind === "line"}`}
          kind={bar.kind}
          initial={bar.initial}
          field={front}
          readOnly={!active.writable}
          onClose={closeBar}
          apiRef={search}
        />
      )}

      {docs
        .filter((doc) => doc.kind === "text")
        .map((doc) => (
          <CodeField
            key={`${doc.project}::${doc.path}`}
            text={doc.text}
            language={languageOf(doc.path)}
            label={`Text of ${doc.path}`}
            readOnly={!doc.writable}
            shown={visible && doc === active}
            apiRef={(api) => {
              if (api) fields.current.set(doc, api);
              else fields.current.delete(doc);
              if (doc === active) front.current = api;
            }}
            onChange={(text) => {
              editor.edit(doc, text);
              search.current?.textChanged();
            }}
            onCursor={(line, column) => doc === active && status.current?.move(line, column)}
          />
        ))}

      {!active && (
        <div className="editor-empty">
          <p>Choose a file on the left, or find one by its name.</p>
          <button type="button" className="btn" onClick={onFindFile}>
            Find a file <kbd>Ctrl+P</kbd>
          </button>
        </div>
      )}
      {active && active.kind !== "text" && (
        <div className="editor-empty">
          {active.kind === "loading" && <p aria-busy="true">Reading…</p>}
          {active.kind === "image" && <img src={active.picture} alt={active.path} />}
          {active.kind === "binary" && <p>This is not a text file, so it cannot be edited here.</p>}
          {active.kind === "large" && <p>This file is larger than 2 MB, so it cannot be edited here.</p>}
          {active.kind === "error" && <p role="alert">{active.problem}</p>}
        </div>
      )}

      {active?.kind === "text" && <StatusLine key={`${active.project}::${active.path}`} doc={active} apiRef={status} />}

      {closing && (
        <CloseQuestion
          names={[docName(closing.path)]}
          onCancel={() => setClosing(null)}
          onDrop={() => {
            setClosing(null);
            editor.close(closing);
          }}
          onSave={() => {
            setClosing(null);
            void (async () => {
              if (!(await editor.save(closing))) editor.show(closing.path);
              else if (!isDirty(closing)) editor.close(closing); // else something was typed while it was saved
            })();
          }}
        />
      )}
    </div>
  );
}
