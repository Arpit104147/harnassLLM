import { type KeyboardEvent, type ReactNode, useEffect, useRef, useState } from "react";
import { Check, ChevronDown, ChevronRight } from "lucide-react";
import type { LoadedModelInfo } from "../../api/client";
import { effortName, modelName } from "../../utils/describe";

const SHORTLIST = 4;

export interface EffortChoice {
  levels: string[];
  current: string;
  standard: string;
}

/** Loaded models first, then the rest in the order given. The current one is always listed. */
export function shortlist(models: LoadedModelInfo[], activeId: string): LoadedModelInfo[] {
  const ranked = [...models].sort((a, b) => Number(b.is_loaded) - Number(a.is_loaded));
  const top = ranked.slice(0, SHORTLIST);
  const active = models.find((m) => m.model_id === activeId);
  if (active && !top.includes(active)) top[top.length - 1] = active;
  return top;
}

function Choice({
  checked,
  children,
  hint,
  onChoose,
}: {
  checked: boolean;
  children: ReactNode;
  hint?: ReactNode;
  onChoose: () => void;
}) {
  return (
    <button
      type="button"
      role="menuitemradio"
      aria-checked={checked}
      className="menu-item"
      onClick={onChoose}
    >
      <span className="menu-label">{children}</span>
      {checked ? <Check size={15} className="menu-check" /> : hint}
    </button>
  );
}

/** One menu for the model and how much it thinks. Levels come from the model itself. */
export function ModelMenu({
  models,
  activeId,
  offline,
  effort,
  keepThinking,
  onSelectModel,
  onSelectEffort,
  onToggleKeepThinking,
  onManageModels,
}: {
  models: LoadedModelInfo[];
  activeId: string;
  offline: boolean;
  effort: EffortChoice | null;
  /** null when the model cannot use its earlier thinking */
  keepThinking: boolean | null;
  onSelectModel: (id: string) => void;
  onSelectEffort: (level: string) => void;
  onToggleKeepThinking: () => void;
  onManageModels: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [submenu, setSubmenu] = useState<"effort" | "models" | null>(null);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const buttonRef = useRef<HTMLButtonElement | null>(null);

  const top = shortlist(models, activeId);
  const others = models.filter((m) => !top.includes(m));
  const onOff = effort?.levels.every((l) => l === "off" || l === "on") ?? false;
  const effortTitle = onOff ? "Thinking" : "Effort";
  // "Off" next to a model name says nothing, so on/off models only show when they do think
  const effortLabel = !effort ? "" : !onOff ? effortName(effort.current) : effort.current === "on" ? "Thinking" : "";

  const close = () => {
    setOpen(false);
    setSubmenu(null);
    buttonRef.current?.focus();
  };

  useEffect(() => {
    if (!open) return;
    const onPointer = (e: PointerEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) {
        setOpen(false);
        setSubmenu(null);
      }
    };
    document.addEventListener("pointerdown", onPointer);
    return () => document.removeEventListener("pointerdown", onPointer);
  }, [open]);

  // Start on the current choice, so the arrow keys work right away
  useEffect(() => {
    if (!open) return;
    const menus = rootRef.current?.querySelectorAll<HTMLElement>('[role="menu"]');
    const menu = submenu ? menus?.[1] : menus?.[0];
    const start =
      menu?.querySelector<HTMLElement>('[aria-checked="true"]') ??
      menu?.querySelector<HTMLElement>("button");
    start?.focus();
  }, [open, submenu]);

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (!open) return;
    const menu = (e.target as HTMLElement).closest('[role="menu"]');
    const items = [...(menu?.querySelectorAll<HTMLElement>(":scope > button") ?? [])];
    const at = items.indexOf(e.target as HTMLElement);
    const digit = Number(e.key);
    if (e.key === "Escape" || (e.key === "ArrowLeft" && submenu)) {
      if (submenu) setSubmenu(null);
      else close();
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      const step = e.key === "ArrowDown" ? 1 : -1;
      items[(at + step + items.length) % items.length]?.focus();
    } else if (e.key === "ArrowRight" && items[at]?.getAttribute("aria-haspopup")) {
      items[at].click();
    } else if (!submenu && digit >= 1 && digit <= top.length) {
      onSelectModel(top[digit - 1].model_id);
      close();
    } else {
      return;
    }
    e.preventDefault();
    e.stopPropagation();
  };

  const choose = (id: string) => {
    onSelectModel(id);
    close();
  };
  const active = models.find((m) => m.model_id === activeId);
  const label = activeId
    ? (active?.display_name ?? modelName(activeId))
    : offline
      ? "No model server"
      : "Choose a model";

  return (
    <div className="model-menu" ref={rootRef} onKeyDown={onKeyDown}>
      <button
        ref={buttonRef}
        type="button"
        className="model-button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`Model: ${label}${effort ? `, ${effortTitle}: ${effortName(effort.current)}` : ""}`}
        onClick={() => (open ? close() : setOpen(true))}
      >
        <span>{label}</span>
        {effortLabel && <span className="muted">{effortLabel}</span>}
        <ChevronDown size={14} />
      </button>

      {open && (
        <div className="menu" role="menu" aria-label="Model">
          {top.map((m, idx) => (
            <Choice
              key={m.model_id}
              checked={m.model_id === activeId}
              hint={<span className="menu-hint">{idx + 1}</span>}
              onChoose={() => choose(m.model_id)}
            >
              {m.display_name ?? modelName(m.model_id)}
              {m.is_loaded && <span className="live-dot" role="img" aria-label="Loaded" title="Loaded" />}
            </Choice>
          ))}
          {top.length === 0 && (
            <p className="menu-text">
              {offline
                ? "No model server is running. Start LM Studio or Unsloth Studio."
                : "No models found yet."}
            </p>
          )}
          <div className="menu-line" />
          {effort && (
            <button
              type="button"
              role="menuitem"
              className="menu-item"
              aria-haspopup="menu"
              aria-expanded={submenu === "effort"}
              onClick={() => setSubmenu((v) => (v === "effort" ? null : "effort"))}
            >
              <span className="menu-label">{effortTitle}</span>
              <span className="menu-hint">{effortName(effort.current)}</span>
              <ChevronRight size={14} />
            </button>
          )}
          {others.length > 0 && (
            <button
              type="button"
              role="menuitem"
              className="menu-item"
              aria-haspopup="menu"
              aria-expanded={submenu === "models"}
              onClick={() => setSubmenu((v) => (v === "models" ? null : "models"))}
            >
              <span className="menu-label">More models</span>
              <ChevronRight size={14} />
            </button>
          )}
          <button
            type="button"
            role="menuitem"
            className="menu-item"
            onClick={() => {
              close();
              onManageModels();
            }}
          >
            <span className="menu-label">Model settings</span>
          </button>

          {submenu === "effort" && effort && (
            <div className="menu submenu" role="menu" aria-label={effortTitle}>
              <p className="menu-text">
                {onOff
                  ? "Thinking first gives better answers to hard questions, but takes longer."
                  : "Higher effort means more thinking before the answer. It takes longer."}
              </p>
              {effort.levels.map((level) => (
                <Choice
                  key={level}
                  checked={level === effort.current}
                  hint={level === effort.standard ? <span className="tag">Standard</span> : undefined}
                  onChoose={() => {
                    onSelectEffort(level);
                    close();
                  }}
                >
                  {effortName(level)}
                </Choice>
              ))}
              {keepThinking !== null && (
                <>
                  <div className="menu-line" />
                  <button
                    type="button"
                    role="menuitemcheckbox"
                    aria-checked={keepThinking}
                    className="menu-item tall"
                    onClick={onToggleKeepThinking}
                  >
                    <span className="menu-label">
                      Keep earlier thinking
                      <small>Helps with long tasks, but fills the context faster.</small>
                    </span>
                    <span className={`switch ${keepThinking ? "on" : ""}`} aria-hidden="true" />
                  </button>
                </>
              )}
            </div>
          )}
          {submenu === "models" && (
            <div className="menu submenu scroll" role="menu" aria-label="More models">
              {others.map((m) => (
                <Choice
                  key={m.model_id}
                  checked={m.model_id === activeId}
                  onChoose={() => choose(m.model_id)}
                >
                  {m.display_name ?? modelName(m.model_id)}
                </Choice>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
