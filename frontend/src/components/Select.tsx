import { type KeyboardEvent, useEffect, useId, useRef, useState } from "react";
import { Check, ChevronsUpDown } from "lucide-react";
import { useFloating } from "./useFloating";

export type Option<T> = [T, string];

/** A menu to choose one thing from, drawn by the app so that it looks the same everywhere. */
export function Select<T extends string | number | boolean | null>({
  label,
  value,
  options,
  onChange,
}: {
  /** The name for screen readers */
  label: string;
  value: T;
  options: Option<T>[];
  onChange: (value: T) => void;
}) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [at, setAt] = useState(0);
  const button = useRef<HTMLButtonElement | null>(null);
  const list = useRef<HTMLUListElement | null>(null);
  const chosen = Math.max(0, options.findIndex(([v]) => v === value));
  const style = useFloating(button, list, open, () => setOpen(false));

  useEffect(() => {
    if (open) list.current?.children[at]?.scrollIntoView?.({ block: "nearest" });
  }, [open, at, style]);

  const show = () => {
    setAt(chosen);
    setOpen(true);
  };
  const take = (index: number) => {
    setOpen(false);
    if (options[index] && options[index][0] !== value) onChange(options[index][0]);
  };
  const onKeyDown = (e: KeyboardEvent) => {
    const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
    const letter = e.key.length === 1 && e.key !== " " && !e.ctrlKey && !e.metaKey && !e.altKey;
    if (!open) {
      if (step || e.key === "Enter" || e.key === " ") {
        if (e.ctrlKey || e.metaKey) return; // the window's own shortcut
        show();
      } else return;
    } else if (step) setAt((n) => (n + step + options.length) % options.length);
    else if (e.key === "Home") setAt(0);
    else if (e.key === "End") setAt(options.length - 1);
    else if (e.key === "Enter" || e.key === " ") take(at);
    else if (e.key === "Escape") setOpen(false);
    else if (e.key === "Tab") return setOpen(false);
    else if (!letter) return;
    if (open && letter) {
      const order = options.map((_, i) => (at + 1 + i) % options.length);
      const found = order.find((i) => options[i][1].toLowerCase().startsWith(e.key.toLowerCase()));
      if (found !== undefined) setAt(found);
    }
    // Escape closes only the menu, not the window around it
    e.preventDefault();
    e.stopPropagation();
  };

  return (
    <span className="select">
      <button
        ref={button}
        type="button"
        role="combobox"
        className="select-button"
        aria-label={label}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        aria-activedescendant={open ? `${id}-${at}` : undefined}
        onClick={() => (open ? setOpen(false) : show())}
        onKeyDown={onKeyDown}
        // Safari and WebKit do not focus a clicked button, and the keys must work after a click
        onPointerDown={(e) => {
          e.preventDefault();
          button.current?.focus();
        }}
        onBlur={() => setOpen(false)}
      >
        <span>{options[chosen]?.[1]}</span>
        <ChevronsUpDown size={13} aria-hidden="true" />
      </button>
      {open && (
        <ul ref={list} id={id} role="listbox" aria-label={label} className="select-list" style={style}>
          {options.map(([v, words], index) => (
            <li
              key={String(v)}
              id={`${id}-${index}`}
              role="option"
              aria-selected={index === chosen}
              className={index === at ? "at" : undefined}
              onPointerMove={() => setAt(index)}
              onPointerDown={(e) => e.preventDefault()}
              onClick={() => take(index)}
            >
              <Check size={13} aria-hidden="true" />
              {words}
            </li>
          ))}
        </ul>
      )}
    </span>
  );
}
