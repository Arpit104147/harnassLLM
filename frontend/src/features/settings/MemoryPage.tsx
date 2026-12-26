import { useCallback, useEffect, useState } from "react";
import { Pin, Plus, Search, Trash2 } from "lucide-react";
import type { MemoryCategory, MemoryEntry } from "../../api/v049";
import type { Harness } from "../../state/useHarness";
import type { PageProps } from "./draft";
import { SettingRow } from "./SettingRow";

const CATEGORIES: MemoryCategory[] = ["preference", "fact", "setup", "decision"];

export function MemoryPage({ h, draft, set }: PageProps & { h: Harness }) {
  const [items, setItems] = useState<MemoryEntry[]>([]);
  const [query, setQuery] = useState("");
  const [newText, setNewText] = useState("");
  const [newCategory, setNewCategory] = useState<MemoryCategory>("fact");
  const [newPinned, setNewPinned] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    if (!h.client) return;
    try {
      const data = await h.client.listMemories(query.trim());
      setItems(data);
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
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
      setNewText("");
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
    if (!h.client || !window.confirm("Remove all saved cross-chat memories?")) return;
    try {
      await h.client.clearMemories();
      setItems([]);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <>
      <SettingRow
        name="Cross-chat memory"
        hint="Remembers explicit preferences and setup details across chats (passwords and API keys are never saved). Use /remember or /forget anytime."
      >
        <input
          type="checkbox"
          aria-label="Enable cross-chat memory"
          checked={draft.memory_enabled}
          onChange={(e) => set({ memory_enabled: e.target.checked })}
        />
      </SettingRow>

      <div className="v049-memory-add">
        <input
          type="text"
          className="input-line"
          placeholder="Add a fact or preference to remember…"
          aria-label="New memory"
          value={newText}
          onChange={(e) => setNewText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              void add();
            }
          }}
        />
        <select
          className="input-line"
          aria-label="Memory category"
          value={newCategory}
          onChange={(e) => setNewCategory(e.target.value as MemoryCategory)}
        >
          {CATEGORIES.map((c) => (
            <option key={c} value={c}>
              {c}
            </option>
          ))}
        </select>
        <label className="v049-inline-check">
          <input type="checkbox" checked={newPinned} onChange={(e) => setNewPinned(e.target.checked)} />
          Pin
        </label>
        <button type="button" className="btn small primary" disabled={busy || newText.trim().length < 3} onClick={() => void add()}>
          <Plus size={14} /> Add
        </button>
      </div>

      <div className="v049-memory-toolbar">
        <div className="v049-search-inline">
          <Search size={13} />
          <input
            type="search"
            className="input-line"
            placeholder="Filter memories…"
            aria-label="Filter memories"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
        {items.length > 0 && (
          <button type="button" className="btn small plain" onClick={() => void clearAll()}>
            Clear all
          </button>
        )}
      </div>

      {error && <p className="error-text">{error}</p>}

      {items.length === 0 ? (
        <p className="hint">No memories saved yet.</p>
      ) : (
        <ul className="plain-list v049-memory-list" aria-label="Saved memories">
          {items.map((item) => (
            <li key={item.id} className="v049-memory-row">
              <span className="tag">{item.category}</span>
              <span className="v049-memory-text">{item.content}</span>
              <button
                type="button"
                className={`ghost-btn ${item.pinned ? "active" : ""}`}
                aria-label={item.pinned ? "Unpin memory" : "Pin memory"}
                title={item.pinned ? "Pinned (always included)" : "Pin (always included)"}
                onClick={() => void togglePin(item)}
              >
                <Pin size={13} />
              </button>
              <button
                type="button"
                className="ghost-btn"
                aria-label="Delete memory"
                title="Delete memory"
                onClick={() => void remove(item.id)}
              >
                <Trash2 size={13} />
              </button>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}
