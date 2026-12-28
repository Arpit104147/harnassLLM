import { useCallback, useEffect, useRef, useState } from "react";
import {
  FileSpreadsheet,
  FileText,
  Layers,
  MessageSquarePlus,
  Trash2,
  Upload,
} from "lucide-react";
import type { ChatSpace, SpaceDocument } from "../../api/v049";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import type { Harness } from "../../state/useHarness";

const STARTER_TEMPLATES = [
  {
    label: "Exam Prep",
    name: "Exam Prep",
    description: "Syllabi, lecture PDFs, and past papers",
    instructions: "Explain concepts step by step and cite page numbers or sheet names from my files.",
  },
  {
    label: "Research Notes",
    name: "Research Notes",
    description: "Papers, articles, and comparison notes",
    instructions: "Answer strictly from the shared sources first, note any gaps clearly, and cite filenames.",
  },
  {
    label: "Work & Docs",
    name: "Work & Docs",
    description: "Handbooks, spreadsheets, and policies",
    instructions: "Be concise and quote exact figures, dates, and sheet names when referencing the files.",
  },
] as const;

const ACCEPTED_FILES = ".pdf,.docx,.odt,.xlsx,.txt,.md,.csv,.json";

function fileExtBadge(filename: string): string {
  const ext = filename.split(".").pop()?.toLowerCase() ?? "";
  if (["pdf", "docx", "odt", "xlsx", "csv", "txt", "md", "json"].includes(ext)) {
    return ext.toUpperCase();
  }
  return "FILE";
}

function fileIcon(filename: string) {
  const ext = filename.split(".").pop()?.toLowerCase() ?? "";
  if (ext === "xlsx" || ext === "csv") return <FileSpreadsheet size={15} className="space-doc-icon" />;
  return <FileText size={15} className="space-doc-icon" />;
}

function estimateTokens(text: string): number {
  const trimmed = text.trim();
  return trimmed ? Math.max(1, Math.round(trimmed.length / 3.7)) : 0;
}

export function SpaceDialog({
  h,
  space,
  onClose,
  onChanged,
  onStartChat,
}: {
  h: Harness;
  space: ChatSpace | null;
  onClose: () => void;
  onChanged: (saved?: ChatSpace) => void;
  onStartChat?: (spaceId: string) => void;
}) {
  const [name, setName] = useState(space?.name ?? "");
  const [description, setDescription] = useState(space?.description ?? "");
  const [instructions, setInstructions] = useState(space?.instructions ?? "");
  const [docs, setDocs] = useState<SpaceDocument[]>([]);
  const [stagedFiles, setStagedFiles] = useState<File[]>([]);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [statusText, setStatusText] = useState("");
  const [error, setError] = useState("");
  const fileRef = useRef<HTMLInputElement | null>(null);
  /** The new space, when one of its files could not be added. The next try goes on with it */
  const made = useRef<ChatSpace | null>(null);

  const loadDocs = useCallback(async () => {
    if (!h.client || !space) return;
    try {
      setDocs(await h.client.listSpaceDocuments(space.id));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [h.client, space]);

  useEffect(() => {
    void loadDocs();
  }, [loadDocs]);

  const applyTemplate = (tpl: (typeof STARTER_TEMPLATES)[number]) => {
    setName(tpl.name);
    setDescription(tpl.description);
    setInstructions(tpl.instructions);
    setError("");
  };

  const handleFiles = async (incoming: FileList | File[] | null) => {
    if (!incoming) return;
    const list = Array.from(incoming);
    if (fileRef.current) fileRef.current.value = ""; // so that the same file can be chosen again
    if (list.length === 0) return;

    if (!space) {
      setStagedFiles((prev) => {
        const seen = new Set(prev.map((f) => `${f.name}:${f.size}`));
        return [...prev, ...list.filter((f) => !seen.has(`${f.name}:${f.size}`))];
      });
      return;
    }

    if (!h.client) return;
    setBusy(true);
    setError("");
    try {
      for (const file of list) {
        setStatusText(`Uploading ${file.name}…`);
        await h.client.uploadSpaceDocument(space.id, file);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      // Those before the one that failed are there
      setDocs(await h.client.listSpaceDocuments(space.id).catch(() => docs));
      onChanged();
      setStatusText("");
      setBusy(false);
    }
  };

  const save = async () => {
    if (!h.client || !name.trim()) return;
    setBusy(true);
    setError("");
    try {
      const facts = { name: name.trim(), description: description.trim(), instructions: instructions.trim() };
      const known = space ?? made.current;
      const saved = known ? await h.client.updateSpace(known.id, facts) : await h.client.createSpace(facts);
      if (!space) {
        made.current = saved;
        for (const file of stagedFiles) {
          setStatusText(`Adding ${file.name}…`);
          await h.client.uploadSpaceDocument(saved.id, file);
          setStagedFiles((prev) => prev.filter((f) => f !== file));
        }
      }
      onChanged(saved);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setStatusText("");
      if (made.current) onChanged(made.current);
    } finally {
      setBusy(false);
    }
  };

  const removeDoc = async (docId: string) => {
    if (!h.client || !space) return;
    try {
      await h.client.deleteSpaceDocument(space.id, docId);
      setDocs((prev) => prev.filter((d) => d.id !== docId));
      onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const removeSpace = async () => {
    if (!h.client || !space) return;
    setConfirmDelete(false);
    setBusy(true);
    try {
      await h.client.deleteSpace(space.id);
      onChanged();
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  };

  const instTokens = estimateTokens(instructions);

  return (
    <Dialog title={space ? space.name : "New Chat Space"} size="medium" onClose={onClose}>
      <form
        className="space-dialog-form"
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <div className="dialog-body space-dialog-body">
          <div className="space-intro">
            <span className="space-intro-icon" aria-hidden="true">
              <Layers size={16} />
            </span>
            <p className="space-intro-text">
              Share PDFs, Excel sheets, Word/ODT docs, and instructions across unlimited chats without re-uploading.
            </p>
          </div>

          {!space && (
            <div className="space-templates" role="group" aria-label="Quick templates">
              {STARTER_TEMPLATES.map((tpl) => (
                <button
                  key={tpl.label}
                  type="button"
                  className={`space-template-chip ${name === tpl.name ? "active" : ""}`}
                  onClick={() => applyTemplate(tpl)}
                >
                  {tpl.label}
                </button>
              ))}
            </div>
          )}

          <div className="space-fields-grid">
            <Field label="Name">
              <input
                type="text"
                className="input-line"
                data-focus
                placeholder="e.g. Exam Prep, Taxes, Thesis"
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </Field>
            <Field label="Description">
              <input
                type="text"
                className="input-line"
                placeholder="Optional short note"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
              />
            </Field>
          </div>

          <Field
            label="Shared instructions"
            hint={
              instTokens > 0
                ? `Added to every chat in this Space (~${instTokens} tokens).`
                : "Optional guidance added to every chat in this Space."
            }
          >
            <textarea
              className="input-line space-textarea"
              rows={3}
              placeholder="e.g. Cite page or sheet names when answering from these files."
              value={instructions}
              onChange={(e) => setInstructions(e.target.value)}
            />
          </Field>

          <section className="space-docs-section" aria-label="Shared documents">
            <div className="space-docs-head">
              <span className="space-docs-title">
                Shared documents
                {(space ? docs.length : stagedFiles.length) > 0 && (
                  <span className="space-count-pill">
                    {space ? docs.length : stagedFiles.length}
                  </span>
                )}
              </span>
              <input
                ref={fileRef}
                type="file"
                multiple
                accept={ACCEPTED_FILES}
                hidden
                onChange={(e) => void handleFiles(e.target.files)}
              />
              <button
                type="button"
                className="btn small"
                disabled={busy}
                onClick={() => fileRef.current?.click()}
              >
                <Upload size={13} /> Add files
              </button>
            </div>

            <div
              className={`space-dropzone ${dragging ? "dragging" : ""}`}
              onDragOver={(e) => {
                e.preventDefault();
                setDragging(true);
              }}
              onDragLeave={() => setDragging(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDragging(false);
                void handleFiles(e.dataTransfer.files);
              }}
            >
              {space ? (
                docs.length === 0 ? (
                  <div className="space-dropzone-empty">
                    <Upload size={16} />
                    <span>Drop PDF, Word, LibreOffice, Excel (.xlsx), or text files here</span>
                  </div>
                ) : (
                  <ul className="space-doc-list">
                    {docs.map((doc) => (
                      <li key={doc.id} className="space-doc-item">
                        {fileIcon(doc.filename)}
                        <span className="space-doc-name" title={doc.filename}>
                          {doc.filename}
                        </span>
                        <span className="space-ext-badge">{fileExtBadge(doc.filename)}</span>
                        <span className="space-doc-meta">
                          {doc.pages ? `${doc.pages}p` : `~${doc.tokens}t`}
                        </span>
                        {doc.ocr && <span className="space-ocr-badge">OCR</span>}
                        <button
                          type="button"
                          className="ghost-btn space-doc-del"
                          aria-label={`Remove ${doc.filename}`}
                          onClick={() => void removeDoc(doc.id)}
                        >
                          <Trash2 size={13} />
                        </button>
                      </li>
                    ))}
                  </ul>
                )
              ) : stagedFiles.length === 0 ? (
                <button
                  type="button"
                  className="space-dropzone-empty space-dropzone-btn"
                  onClick={() => fileRef.current?.click()}
                >
                  <Upload size={16} />
                  <span>Drop files here or click to attach (optional — PDF, DOCX, XLSX, TXT)</span>
                </button>
              ) : (
                <ul className="space-doc-list">
                  {stagedFiles.map((file, idx) => (
                    <li key={`${file.name}-${idx}`} className="space-doc-item">
                      {fileIcon(file.name)}
                      <span className="space-doc-name" title={file.name}>
                        {file.name}
                      </span>
                      <span className="space-ext-badge">{fileExtBadge(file.name)}</span>
                      <span className="space-doc-meta">
                        {file.size >= 1024 * 1024
                          ? `${(file.size / (1024 * 1024)).toFixed(1)} MB`
                          : `${Math.max(1, Math.round(file.size / 1024))} KB`}
                      </span>
                      <button
                        type="button"
                        className="ghost-btn space-doc-del"
                        aria-label={`Remove ${file.name}`}
                        onClick={() => setStagedFiles((prev) => prev.filter((_, i) => i !== idx))}
                      >
                        <Trash2 size={13} />
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </section>

          {statusText && <p className="space-status-text">{statusText}</p>}
          {error && <p className="error-text space-error">{error}</p>}
        </div>

        <footer className="dialog-foot">
          {space && (
            <button
              type="button"
              className="btn plain space-delete-btn"
              disabled={busy}
              onClick={() => setConfirmDelete(true)}
            >
              Delete space
            </button>
          )}
          <span className="grow" />
          {space && onStartChat && (
            <button
              type="button"
              className="btn"
              disabled={busy}
              onClick={() => {
                onClose();
                onStartChat(space.id);
              }}
            >
              <MessageSquarePlus size={14} /> New chat
            </button>
          )}
          <button type="button" className="btn plain" disabled={busy} onClick={onClose}>
            {space ? "Close" : "Cancel"}
          </button>
          <button type="submit" className="btn primary" disabled={busy || !name.trim()}>
            {busy ? "Saving…" : space ? "Save" : "Create space"}
          </button>
        </footer>
      </form>
      {confirmDelete && space && (
        <ConfirmDialog
          title="Delete space"
          message={`Delete space "${space.name}" and its shared documents? Chats inside it will stay.`}
          confirmLabel="Delete space"
          danger
          busy={busy}
          onConfirm={() => void removeSpace()}
          onCancel={() => setConfirmDelete(false)}
        />
      )}
    </Dialog>
  );
}
