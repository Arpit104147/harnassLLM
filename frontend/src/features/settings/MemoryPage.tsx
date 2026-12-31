import { useCallback, useEffect, useRef, useState } from "react";
import { Brain, Check, Pencil, Pin, Plus, Search, Trash2, X } from "lucide-react";
import type { MemoryCategory, MemoryEntry } from "../../api/v049";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import type { Harness } from "../../state/useHarness";
import { emptied } from "../../utils/typedOn";
import { Switch } from "../models/load/controls";
import type { PageProps } from "./draft";
import { SettingRow } from "./SettingRow";

const CATEGORIES: { id: MemoryCategory; label: string }[] = [
  { id: "fact", label: "Fact" },
  { id: "preference", label: "Preference" },
  { id: "setup", label: "Setup" },
  { id: "decision", label: "Decision" },
];

const STARTERS: { text: string; category: MemoryCategory }[] = [
  { text: "Keep answers concise and direct with examples only when asked.", category: "preference" },
  { text: "Use pytest and type hints for Python projects.", category: "setup" },
  { text: "Prefer explaining trade-offs briefly before major refactors.", category: "decision" },
];

/** The folder of the project a memory belongs to, or nothing when it is for every chat. */
const projectOf = (item: MemoryEntry) => (item.scope?.startsWith("project:") ? item.scope.slice("project:".length) : "");
const folderName = (path: string) => path.split(/[\\/]/).filter(Boolean).pop() ?? path;

/** What "Clear stale" asks first: how many memories go, and of which projects. */
function staleQuestion(stale: MemoryEntry[]): string {
  const counts = new Map<string, number>();
  for (const item of stale) counts.set(projectOf(item), (counts.get(projectOf(item)) ?? 0) + 1);
  const projects = [...counts].map(([path, count]) => `${folderName(path)} (${count})`).join(", ");
  const what = stale.length === 1 ? "1 memory whose code" : `${stale.length} memories whose code`;
  return `Remove ${what} changed since, of ${projects}? On another Git branch they may be right again. This cannot be undone.`;
}

export function MemoryPage({ h, draft, set }: PageProps & { h: Harness }) {
  const [items, setItems] = useState<MemoryEntry[]>([]);
  const [query, setQuery] = useState("");
  const [newText, setNewText] = useState("");
  const [newCategory, setNewCategory] = useState<MemoryCategory>("fact");
  const [newPinned, setNewPinned] = useState(false);
  const [busy, setBusy] = useState(false);
  const [confirmClear, setConfirmClear] = useState(false);
  const [stale, setStale] = useState<MemoryEntry[]>([]); // what "Clear stale" would remove, while it asks
  const [error, setError] = useState("");
  const [editing, setEditing] = useState<{ id: number; text: string } | null>(null);

  const asked = useRef(0);
  const load = useCallback(async () => {
    if (!h.client) return;
    const mine = ++asked.current; // the answer to an earlier filter can come last
    try {
      const data = await h.client.listMemories(query.trim());
      if (mine !== asked.current) return;
      setItems(data);
      setError("");
    } catch (err) {
      if (mine === asked.current) setError(err instanceof Error ? err.message : String(err));
    }
  }, [h.client, query]);

  useEffect(() => {
    void load();
  }, [load]);

  const add = async () => {
    if (!h.client || newText.trim().length < 3) return;
    setBusy(true);
    try {
      await h.client.createMemory({
        content: newText.trim(),
        category: newCategory,
        pinned: newPinned,
        scope: "global",
      });
      setNewText(emptied(newText));
      setNewPinned(false);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const togglePin = async (item: MemoryEntry) => {
    if (!h.client) return;
    try {
      await h.client.updateMemory(item.id, { pinned: !item.pinned });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const saveEdit = async () => {
    if (!h.client || !editing || editing.text.trim().length < 3) return;
    try {
      await h.client.updateMemory(editing.id, { content: editing.text.trim() });
      setEditing(null);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const keep = async (item: MemoryEntry) => {
    if (!h.client) return;
    try {
      await h.client.updateMemory(item.id, { confirm: true });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const askClearStale = async () => {
    if (!h.client) return;
    try {
      const found = await h.client.listStaleMemories(); // of all projects, also those the filter hides
      setStale(found);
      if (found.length === 0) await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const clearStale = async () => {
    if (!h.client) return;
    setStale([]);
    try {
      await h.client.clearStaleMemories();
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const remove = async (id: number) => {
    if (!h.client) return;
    try {
      await h.client.deleteMemory(id);
      setItems((prev) => prev.filter((x) => x.id !== id));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const clearAll = async () => {
    if (!h.client) return;
    setConfirmClear(false);
    try {
      await h.client.clearMemories();
      setItems([]);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const pinnedCount = items.filter((i) => i.pinned).length;
  const staleCount = items.filter((i) => i.stale).length;
  const canAdd = !busy && newText.trim().length >= 3;

  return (
    <div className="mem-page">
      <SettingRow
        name="Cross-chat memory"
        hint="Remembers explicit preferences and setup details across chats. Passwords and API keys are never saved."
      >
        <Switch
          label="Enable cross-chat memory"
          on={draft.memory_enabled}
          onChange={(next) => set({ memory_enabled: next })}
        />
      </SettingRow>

      <div className="mem-add-card">
        <input
          type="text"
          className="input-line mem-add-input"
          placeholder="Add a fact, preference, or setup detail to remember…"
          aria-label="New memory"
          value={newText}
          onChange={(e) => setNewText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && canAdd) {
              e.preventDefault();
              void add();
            }
          }}
        />
        <div className="mem-add-bar">
          <div className="mem-cat-pills" role="radiogroup" aria-label="Memory category">
            {CATEGORIES.map((c) => (
              <button
                key={c.id}
                type="button"
                role="radio"
                aria-checked={newCategory === c.id}
                className={`mem-cat-pill ${newCategory === c.id ? "active" : ""}`}
                onClick={() => setNewCategory(c.id)}
              >
                {c.label}
              </button>
            ))}
          </div>
          <span className="grow" />
          <div className="mem-add-actions">
            <button
              type="button"
              className={`btn small mem-pin-toggle ${newPinned ? "active" : ""}`}
              aria-pressed={newPinned}
              title="Pinned memories are always included in context"
              onClick={() => setNewPinned((v) => !v)}
            >
              <Pin size={13} />
              <span>{newPinned ? "Pinned" : "Pin"}</span>
            </button>
            <button
              type="button"
              className="btn small primary mem-submit-btn"
              disabled={!canAdd}
              onClick={() => void add()}
            >
              <Plus size={14} />
              <span>{busy ? "Adding…" : "Add memory"}</span>
            </button>
          </div>
        </div>
      </div>

      <div className="mem-toolbar">
        <label className="search-box mem-search">
          <Search size={14} aria-hidden="true" />
          <input
            type="search"
            placeholder="Filter memories…"
            aria-label="Filter memories"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          {query && (
            <button type="button" aria-label="Clear filter" onClick={() => setQuery("")}>
              <X size={13} />
            </button>
          )}
        </label>
        <div className="mem-meta">
          {items.length > 0 && (
            <span className="muted mem-count">
              {items.length} saved{pinnedCount > 0 ? ` · ${pinnedCount} pinned` : ""}
              {staleCount > 0 ? ` · ${staleCount} stale` : ""}
            </span>
          )}
          {staleCount > 0 && (
            <button
              type="button"
              className="btn small plain mem-clear-btn"
              title="Remove the memories whose code changed since"
              onClick={() => void askClearStale()}
            >
              <Trash2 size={13} />
              <span>Clear stale</span>
            </button>
          )}
          {items.length > 0 && (
            <button type="button" className="btn small plain mem-clear-btn" onClick={() => setConfirmClear(true)}>
              <Trash2 size={13} />
              <span>Clear all</span>
            </button>
          )}
        </div>
      </div>

      {error && <p className="error-text">{error}</p>}

      {items.length === 0 ? (
        <div className="mem-empty">
          <span className="mem-empty-icon" aria-hidden="true">
            <Brain size={18} />
          </span>
          <div className="mem-empty-copy">
            <strong>{query.trim() ? "No matching memories" : "No memories saved yet"}</strong>
            <p className="hint">
              {query.trim()
                ? "Try a different filter term or clear the search box."
                : "Add preferences above, or type /remember and /forget in any chat."}
            </p>
          </div>
          {!query.trim() && (
            <div className="mem-starters" aria-label="Memory examples">
              {STARTERS.map((s) => (
                <button
                  key={s.text}
                  type="button"
                  className="mem-starter-chip"
                  onClick={() => {
                    setNewText(s.text);
                    setNewCategory(s.category);
                  }}
                >
                  <Plus size={12} />
                  <span>{s.text}</span>
                </button>
              ))}
            </div>
          )}
        </div>
      ) : (
        <ul className="plain-list mem-list" aria-label="Saved memories">
          {items.map((item) => (
            <li key={item.id} className={`mem-row ${item.pinned ? "pinned" : ""} ${item.stale ? "stale" : ""}`}>
              <span className={`mem-badge cat-${item.category}`}>{item.category}</span>
              {editing?.id === item.id ? (
                <input
                  type="text"
                  className="input-line mem-edit-input"
                  aria-label="Edit memory"
                  autoFocus
                  value={editing.text}
                  onChange={(e) => setEditing({ id: item.id, text: e.target.value })}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      void saveEdit();
                    } else if (e.key === "Escape") {
                      setEditing(null);
                    }
                  }}
                />
              ) : (
                <span className="mem-text">
                  {item.content}
                  {(projectOf(item) || (item.files?.length ?? 0) > 0) && (
                    <span className="mem-files muted">
                      {projectOf(item) && <span title={projectOf(item)}>{folderName(projectOf(item))}</span>}
                      {projectOf(item) && (item.files?.length ?? 0) > 0 && ": "}
                      {(item.files?.length ?? 0) > 0 && <span>{item.files!.join(", ")}</span>}
                    </span>
                  )}
                </span>
              )}
              {item.stale && (
                <span className="mem-badge mem-stale" title="Its code changed since. Used only when it fits well, marked as maybe out of date.">
                  stale
                </span>
              )}
              <div className="mem-row-actions">
                {item.stale && (
                  <button
                    type="button"
                    className="ghost-btn mem-row-keep"
                    aria-label="Still true"
                    title="Still true (use it again)"
                    onClick={() => void keep(item)}
                  >
                    <Check size={13} />
                  </button>
                )}
                {editing?.id === item.id ? (
                  <button
                    type="button"
                    className="ghost-btn mem-row-save"
                    aria-label="Save memory"
                    title="Save memory"
                    disabled={editing.text.trim().length < 3}
                    onClick={() => void saveEdit()}
                  >
                    <Check size={13} />
                  </button>
                ) : (
                  <button
                    type="button"
                    className="ghost-btn mem-row-edit"
                    aria-label="Edit memory"
                    title="Edit memory"
                    onClick={() => setEditing({ id: item.id, text: item.content })}
                  >
                    <Pencil size={13} />
                  </button>
                )}
                <button
                  type="button"
                  className={`ghost-btn mem-row-pin ${item.pinned ? "active" : ""}`}
                  aria-label={item.pinned ? "Unpin memory" : "Pin memory"}
                  title={item.pinned ? "Pinned (always included)" : "Pin (always included)"}
                  onClick={() => void togglePin(item)}
                >
                  <Pin size={13} />
                </button>
                <button
                  type="button"
                  className="ghost-btn mem-row-del"
                  aria-label="Delete memory"
                  title="Delete memory"
                  onClick={() => void remove(item.id)}
                >
                  <Trash2 size={13} />
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
      {stale.length > 0 && (
        <ConfirmDialog
          title="Clear stale memories"
          message={staleQuestion(stale)}
          confirmLabel={`Remove ${stale.length}`}
          danger
          onConfirm={() => void clearStale()}
          onCancel={() => setStale([])}
        />
      )}
      {confirmClear && (
        <ConfirmDialog
          title="Clear memories"
          message="Remove all saved cross-chat memories? This cannot be undone."
          confirmLabel="Clear all"
          danger
          onConfirm={() => void clearAll()}
          onCancel={() => setConfirmClear(false)}
        />
      )}
    </div>
  );
}
