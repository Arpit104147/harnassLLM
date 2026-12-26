import { useCallback, useEffect, useRef, useState } from "react";
import { FileText, Plus, Trash2, Upload } from "lucide-react";
import type { ChatSpace, SpaceDocument } from "../../api/v049";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import type { Harness } from "../../state/useHarness";

export function SpaceDialog({
  h,
  space,
  onClose,
  onChanged,
}: {
  h: Harness;
  space: ChatSpace | null;
  onClose: () => void;
  onChanged: (saved?: ChatSpace) => void;
}) {
  const [name, setName] = useState(space?.name ?? "");
  const [description, setDescription] = useState(space?.description ?? "");
  const [instructions, setInstructions] = useState(space?.instructions ?? "");
  const [docs, setDocs] = useState<SpaceDocument[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const fileRef = useRef<HTMLInputElement | null>(null);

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

  const save = async () => {
    if (!h.client || !name.trim()) return;
    setBusy(true);
    setError("");
    try {
      const saved = space
        ? await h.client.updateSpace(space.id, {
            name: name.trim(),
            description: description.trim(),
            instructions: instructions.trim(),
          })
        : await h.client.createSpace({
            name: name.trim(),
            description: description.trim(),
            instructions: instructions.trim(),
          });
      onChanged(saved);
      if (!space) onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const upload = async (files: FileList | null) => {
    if (!h.client || !space || !files?.length) return;
    setBusy(true);
    setError("");
    try {
      for (const file of Array.from(files)) {
        await h.client.uploadSpaceDocument(space.id, file);
      }
      await loadDocs();
      onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = "";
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
    if (!window.confirm(`Delete space "${space.name}" and its shared documents? Chats inside it will stay.`)) return;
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

  return (
    <Dialog title={space ? `Space: ${space.name}` : "New Chat Space"} size="medium" onClose={onClose}>
      <div className="v049-space-dialog">
        <Field label="Name">
          <input
            type="text"
            className="input-line"
            placeholder="e.g. Exam Prep, Taxes, Thesis"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </Field>
        <Field label="Description (optional)">
          <input
            type="text"
            className="input-line"
            placeholder="Short note about this shared folder"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </Field>
        <Field label="Shared instructions" hint="Added to every chat in this Space.">
          <textarea
            className="input-line v049-textarea"
            rows={4}
            placeholder="e.g. Cite page or sheet names when answering from these files."
            value={instructions}
            onChange={(e) => setInstructions(e.target.value)}
          />
        </Field>

        {space && (
          <section className="v049-space-docs" aria-label="Shared documents">
            <div className="field-row">
              <strong>Shared documents ({docs.length})</strong>
              <span className="grow" />
              <input
                ref={fileRef}
                type="file"
                multiple
                accept=".pdf,.docx,.odt,.xlsx,.txt,.md,.csv,.json"
                hidden
                onChange={(e) => void upload(e.target.files)}
              />
              <button type="button" className="btn small" disabled={busy} onClick={() => fileRef.current?.click()}>
                <Upload size={13} /> Add files
              </button>
            </div>
            <p className="hint">Every chat in this Space searches these PDFs, Word/ODT docs, Excel sheets, and text files automatically.</p>
            {docs.length === 0 ? (
              <p className="muted">No shared files yet.</p>
            ) : (
              <ul className="plain-list">
                {docs.map((doc) => (
                  <li key={doc.id} className="list-row">
                    <FileText size={14} />
                    <span className="list-row-text" title={doc.filename}>
                      {doc.filename}
                    </span>
                    <span className="muted">{doc.pages ? `${doc.pages}p` : `~${doc.tokens}t`}</span>
                    {doc.ocr && <span className="tag">OCR</span>}
                    <button
                      type="button"
                      className="ghost-btn"
                      aria-label={`Remove ${doc.filename}`}
                      onClick={() => void removeDoc(doc.id)}
                    >
                      <Trash2 size={13} />
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>
        )}

        {error && <p className="error-text">{error}</p>}

        <footer className="dialog-foot">
          {space && (
            <button type="button" className="btn plain error-text" disabled={busy} onClick={() => void removeSpace()}>
              Delete space
            </button>
          )}
          <span className="grow" />
          <button type="button" className="btn plain" onClick={onClose}>
            Close
          </button>
          <button type="button" className="btn primary" disabled={busy || !name.trim()} onClick={() => void save()}>
            <Plus size={14} /> {space ? "Save" : "Create space"}
          </button>
        </footer>
      </div>
    </Dialog>
  );
}
