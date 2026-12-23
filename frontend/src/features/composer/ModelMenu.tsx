import { type KeyboardEvent, useEffect, useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import type { LoadedModelInfo } from "../../api/client";
import { Choice, focusCurrent, useMenu } from "../../components/Menu";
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
  const { open, setOpen, close, rootRef, buttonRef, onKeyDown: moveInMenu } = useMenu();
  const [submenu, setSubmenu] = useState<"effort" | "models" | null>(null);

  const top = shortlist(models, activeId);
  const others = models.filter((m) => !top.includes(m));
  const onOff = effort?.levels.every((l) => l === "off" || l === "on") ?? false;
  const effortTitle = onOff ? "Thinking" : "Effort";
  // "Off" next to a model name says nothing, so on/off models only show when they do think
  const effortLabel = !effort ? "" : !onOff ? effortName(effort.current) : effort.current === "on" ? "Thinking" : "";

  useEffect(() => {
    if (!open) setSubmenu(null);
  }, [open]);
  useEffect(() => {
    if (submenu) focusCurrent(rootRef.current?.querySelector(".submenu"));
    else if (open) focusCurrent(rootRef.current?.querySelector('[role="menu"]'));
  }, [submenu]);

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const digit = Number(e.key);
    const item = (e.target as HTMLElement).closest("button");
    if (submenu && (e.key === "Escape" || e.key === "ArrowLeft")) {
      setSubmenu(null);
    } else if (open && e.key === "ArrowRight" && item?.getAttribute("aria-haspopup")) {
      item.click();
    } else if (open && !submenu && digit >= 1 && digit <= top.length) {
      onSelectModel(top[digit - 1].model_id);
      close();
    } else {
      return moveInMenu(e);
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
