import { type KeyboardEvent, type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { Check } from "lucide-react";

/** One of several options in a menu, of which exactly one is chosen. */
export function Choice({
  checked,
  children,
  hint,
  tall = false,
  disabled = false,
  onChoose,
}: {
  checked: boolean;
  children: ReactNode;
  hint?: ReactNode;
  /** Has a second line that explains it */
  tall?: boolean;
  /** Cannot be chosen, but the keyboard can still reach it and read why */
  disabled?: boolean;
  onChoose: () => void;
}) {
  return (
    <button
      type="button"
      role="menuitemradio"
      aria-checked={checked}
      aria-disabled={disabled || undefined}
      className={`menu-item ${tall ? "tall" : ""}`}
      onClick={disabled ? undefined : onChoose}
    >
      <span className="menu-label">{children}</span>
      {checked ? <Check size={15} className="menu-check" /> : hint}
    </button>
  );
}

/** Start on the current choice, so the arrow keys work right away. */
export function focusCurrent(menu: Element | null | undefined) {
  const start = menu?.querySelector<HTMLElement>('[aria-checked="true"]') ?? menu?.querySelector<HTMLElement>("button");
  start?.focus();
}

/** A menu under a button: Escape or a click elsewhere closes it, and the arrow keys move in it. */
export function useMenu() {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const buttonRef = useRef<HTMLButtonElement | null>(null);

  const close = useCallback(() => {
    setOpen(false);
    buttonRef.current?.focus();
  }, []);

  useEffect(() => {
    if (!open) return;
    focusCurrent(rootRef.current?.querySelector('[role="menu"]'));
    const onPointer = (e: PointerEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", onPointer);
    return () => document.removeEventListener("pointerdown", onPointer);
  }, [open]);

  const onKeyDown = (e: KeyboardEvent<HTMLElement>) => {
    if (!open) return;
    const menu = (e.target as HTMLElement).closest('[role="menu"]');
    // Buttons beside an item, such as its gear, are reached with the arrow to the right
    const items = [...(menu?.querySelectorAll<HTMLElement>(":scope > button, :scope > .menu-pair > :first-child") ?? [])];
    const target = e.target as HTMLElement;
    const pair = target.parentElement?.classList.contains("menu-pair");
    const at = items.indexOf(pair ? (target.parentElement!.firstElementChild as HTMLElement) : target);
    if (e.key === "Escape") close();
    else if (e.key === "ArrowDown") items[(at + 1) % items.length]?.focus();
    else if (e.key === "ArrowUp") items[(at - 1 + items.length) % items.length]?.focus();
    else return;
    e.preventDefault();
    e.stopPropagation();
  };

  return { open, setOpen, close, rootRef, buttonRef, onKeyDown };
}
