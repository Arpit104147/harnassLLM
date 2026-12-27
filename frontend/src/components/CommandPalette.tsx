import { Fragment, useState } from "react";
import { Dialog } from "./Dialog";
import { GROUPS, signOf } from "./paletteSigns";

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
  const rank = (a: PaletteAction) => GROUPS.indexOf(signOf(a.id).group);
  const found = actions
    .filter((a) => words.every((w) => `${a.label} ${a.hint ?? ""}`.toLowerCase().includes(w)))
    .sort((a, b) => rank(a) - rank(b));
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
        {found.map((action, idx) => {
          const { group, Icon } = signOf(action.id);
          const first = idx === 0 || signOf(found[idx - 1].id).group !== group;
          return (
            <Fragment key={action.id}>
              {first && (
                <div className="palette-group" role="presentation">
                  {group}
                </div>
              )}
              <button
                type="button"
                role="option"
                aria-selected={idx === picked}
                // With the arrow keys, the picked one stays in view
                ref={idx === picked ? (el) => el?.scrollIntoView?.({ block: "nearest" }) : undefined}
                className="menu-item"
                onPointerMove={() => idx !== picked && setPicked(idx)}
                onClick={() => run(action)}
              >
                <Icon size={16} strokeWidth={1.8} aria-hidden="true" />
                <span className="menu-label">{action.label}</span>
                {action.hint && <span className="menu-hint">{action.hint}</span>}
              </button>
            </Fragment>
          );
        })}
        {found.length === 0 && <p className="menu-text">Nothing found.</p>}
      </div>
    </Dialog>
  );
}
