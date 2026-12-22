import { useState } from "react";
import { Dialog } from "./Dialog";

export interface PaletteAction {
  id: string;
  label: string;
  hint?: string;
  run: () => void;
}

/** Everything the app can do, found by typing. */
export function CommandPalette({
  actions,
  onClose,
}: {
  actions: PaletteAction[];
  onClose: () => void;
}) {
  const [query, setQuery] = useState("");
  const [picked, setPicked] = useState(0);
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const found = actions.filter((a) =>
    words.every((w) => `${a.label} ${a.hint ?? ""}`.toLowerCase().includes(w)),
  );
  const run = (action: PaletteAction | undefined) => {
    if (!action) return;
    onClose();
    action.run();
  };

  return (
    <Dialog title="Command palette" size="small" hideTitle onClose={onClose}>
      <input
        type="text"
        className="palette-input"
        data-focus
        aria-label="Find a command"
        placeholder="What do you want to do?"
        value={query}
        onChange={(e) => {
          setQuery(e.target.value);
          setPicked(0);
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") run(found[picked]);
          else if (e.key === "ArrowDown") setPicked((i) => Math.min(found.length - 1, i + 1));
          else if (e.key === "ArrowUp") setPicked((i) => Math.max(0, i - 1));
          else return;
          e.preventDefault();
        }}
      />
      <div className="palette-list" role="listbox" aria-label="Commands">
        {found.map((action, idx) => (
          <button
            key={action.id}
            type="button"
            role="option"
            aria-selected={idx === picked}
            className="menu-item"
            onPointerEnter={() => setPicked(idx)}
            onClick={() => run(action)}
          >
            <span className="menu-label">{action.label}</span>
            {action.hint && <span className="menu-hint">{action.hint}</span>}
          </button>
        ))}
        {found.length === 0 && <p className="menu-text">Nothing found.</p>}
      </div>
    </Dialog>
  );
}
