import { type KeyboardEvent, type ReactNode, useEffect, useState } from "react";
import { ChevronDown, ChevronRight, Cloud, Settings } from "lucide-react";
import type { EffortSuggestion, LoadedModelInfo, ProviderType } from "../../api/client";
import { Choice, focusCurrent, useMenu } from "../../components/Menu";
import { useStored } from "../models/load/useStored";
import { priceWords } from "../../utils/cloudKeys";
import { effortName, modelName } from "../../utils/describe";

const SHORTLIST = 4;
const SEARCH_FROM = 12;
const SHOWN = 60;
const LATELY = "harnass_lately_used";
const SOURCES: [ProviderType, string][] = [
  ["llamacpp", "Built-in engine"],
  ["lmstudio", "LM Studio"],
  ["unsloth", "Unsloth Studio"],
  ["openai_compat", "Cloud services"],
];

/** The models of services that were chosen last, newest first. */
function readLately(): string[] {
  try {
    const saved: unknown = JSON.parse(window.localStorage.getItem(LATELY) ?? "[]");
    return Array.isArray(saved) ? saved.filter((id) => typeof id === "string") : [];
  } catch {
    return [];
  }
}

export interface EffortChoice {
  levels: string[];
  /** "auto" when the app picks for each message */
  current: string;
  standard: string;
  /** What the last answer used */
  used?: string;
}

/** Loaded models first, then those used last, then the rest in the order given. The current one is always listed. */
export function shortlist(models: LoadedModelInfo[], activeId: string, lately: string[] = []): LoadedModelInfo[] {
  const place = (m: LoadedModelInfo) => (lately.includes(m.model_id) ? lately.indexOf(m.model_id) : lately.length);
  const ranked = [...models].sort((a, b) => Number(b.is_loaded) - Number(a.is_loaded) || place(a) - place(b));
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
  onSuggest,
  onToggleKeepThinking,
  onManageModels,
  onLoadSettings,
  source,
  onSource,
}: {
  /** Where the models come from, and how to change it for this conversation */
  source?: ProviderType;
  onSource?: (id: ProviderType) => void;
  models: LoadedModelInfo[];
  activeId: string;
  offline: boolean;
  effort: EffortChoice | null;
  /** null when the model cannot use its earlier thinking */
  keepThinking: boolean | null;
  onSelectModel: (id: string) => void;
  onSelectEffort: (level: string) => void;
  /** Which effort fits what stands in the message box. Asked for when the menu opens, so typing never waits for it */
  onSuggest?: (signal: AbortSignal) => Promise<EffortSuggestion | null>;
  onToggleKeepThinking: () => void;
  onManageModels: () => void;
  /** Opens the window to load a model of the app's own engine */
  onLoadSettings: (id: string) => void;
}) {
  const { open, setOpen, close, rootRef, buttonRef, onKeyDown: moveInMenu } = useMenu();
  const [submenu, setSubmenu] = useState<"effort" | "models" | "source" | null>(null);
  const [query, setQuery] = useState("");
  const [fits, setFits] = useState<EffortSuggestion | null>(null);

  const [byHand, setByHand] = useStored("load_by_hand");
  const own = models.some((m) => m.provider === "llamacpp");

  const top = shortlist(models, activeId, readLately());
  const others = models.filter((m) => !top.includes(m));
  const terms = query.toLowerCase().split(/\s+/).filter(Boolean);
  const found = others.filter((m) =>
    terms.every((t) => `${m.display_name ?? ""} ${m.model_id} ${m.service ?? ""}`.toLowerCase().includes(t)),
  );
  const onOff = effort?.levels.every((l) => l === "off" || l === "on") ?? false;
  const effortTitle = onOff ? "Thinking" : "Effort";
  // "Off" next to a model name says nothing, so on/off models only show when they do think
  const auto = effort?.current === "auto";
  const effortLabel = !effort
    ? ""
    : auto
    ? `Auto${effort.used && effort.used !== "auto" ? ` (${effortName(effort.used)})` : ""}`
    : !onOff
    ? effortName(effort.current)
    : effort.current === "on"
    ? "Thinking"
    : "";

  useEffect(() => {
    if (!open) {
      setSubmenu(null);
      setQuery("");
    }
  }, [open]);
  // The message box keeps its text while the menu is open, so once is enough. A late answer is for an older text
  useEffect(() => {
    setFits(null);
    if (!open || !effort || auto || !onSuggest) return;
    const controller = new AbortController();
    void onSuggest(controller.signal).then((found) => !controller.signal.aborted && setFits(found), () => {});
    return () => controller.abort();
  }, [open]);
  useEffect(() => {
    if (submenu) focusCurrent(rootRef.current?.querySelector(".submenu"));
    else if (open) focusCurrent(rootRef.current?.querySelector('[role="menu"]'));
  }, [submenu]);

  const openSettings = (id: string) => {
    close();
    onLoadSettings(id);
  };
  const choose = (id: string) => {
    const model = models.find((m) => m.model_id === id);
    if (byHand && model?.provider === "llamacpp" && !model.is_loaded) return openSettings(id);
    if (model?.service) {
      window.localStorage.setItem(LATELY, JSON.stringify([id, ...readLately().filter((other) => other !== id)].slice(0, 8)));
    }
    onSelectModel(id);
    close();
  };
  /** A model in the list, with the gear for its load settings beside it */
  const entry = (m: LoadedModelInfo, hint?: ReactNode) => {
    const name = m.display_name ?? modelName(m.model_id);
    const choice = (
      <Choice key={m.model_id} checked={m.model_id === activeId} hint={hint} onChoose={() => choose(m.model_id)}>
        {name}
        {m.service ? (
          <small className="menu-service">{[m.service, priceWords(m)].filter(Boolean).join(" · ")}</small>
        ) : (
          m.is_loaded && <span className="live-dot" role="img" aria-label="Loaded" title="Loaded" />
        )}
      </Choice>
    );
    if (m.provider !== "llamacpp") return choice;
    return (
      <div key={m.model_id} className="menu-pair" role="none">
        {choice}
        <button
          type="button"
          role="menuitem"
          tabIndex={-1}
          className="menu-gear"
          aria-label={`Load settings of ${name}`}
          title="Load settings"
          onClick={() => openSettings(m.model_id)}
        >
          <Settings size={14} />
        </button>
      </div>
    );
  };

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const digit = Number(e.key);
    const item = (e.target as HTMLElement).closest("button");
    const gear = item?.parentElement?.classList.contains("menu-pair") ? item.parentElement.lastElementChild : null;
    if (e.key === "ArrowRight" && gear && item !== gear) {
      (gear as HTMLElement).focus();
    } else if (e.key === "ArrowLeft" && gear && item === gear) {
      (gear.previousElementSibling as HTMLElement).focus();
    } else if (submenu && (e.key === "Escape" || e.key === "ArrowLeft")) {
      setSubmenu(null);
    } else if (open && e.key === "ArrowRight" && item?.getAttribute("aria-haspopup")) {
      item.click();
    } else if (open && !submenu && digit >= 1 && digit <= top.length) {
      choose(top[digit - 1].model_id);
    } else {
      return moveInMenu(e);
    }
    e.preventDefault();
    e.stopPropagation();
  };

  const active = models.find((m) => m.model_id === activeId);
  const label = activeId
    ? (active?.display_name ?? modelName(activeId))
    : offline
      ? "No model server"
      : "Choose a model";
  // In a narrow window the start of a long name gives way, not the word that tells two versions apart
  const end = label.match(/ \S{1,7}$/)?.[0] ?? "";

  return (
    <div className="model-menu" ref={rootRef} onKeyDown={onKeyDown}>
      <button
        ref={buttonRef}
        type="button"
        className="model-button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`Model: ${label}${active?.service ? ` at ${active.service}, on the internet` : ""}${effort ? `, ${effortTitle}: ${effortName(effort.current)}` : ""}`}
        onClick={() => (open ? close() : setOpen(true))}
      >
        {active?.service ? (
          <span className="cloud-sign" title={`Your messages are sent to ${active.service}`} aria-hidden="true">
            <Cloud size={15} />
          </span>
        ) : (
          <i className={`core ${active?.is_loaded ? "running" : "off"}`} aria-hidden="true" />
        )}
        <span className="model-label" title={label}>
          <span>{end ? label.slice(0, -end.length) : label}</span>
          {end && <span className="end">{end}</span>}
        </span>
        {effortLabel && <span className="muted">{effortLabel}</span>}
        <ChevronDown size={14} />
      </button>

      {open && (
        <div className="menu" role="menu" aria-label="Model">
          {top.map((m, idx) => entry(m, <span className="menu-hint">{idx + 1}</span>))}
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
          {onSource && source && (
            <button
              type="button"
              role="menuitem"
              className="menu-item"
              aria-haspopup="menu"
              aria-expanded={submenu === "source"}
              onClick={() => setSubmenu((v) => (v === "source" ? null : "source"))}
            >
              <span className="menu-label">Models from</span>
              <span className="menu-hint">{SOURCES.find(([id]) => id === source)?.[1]}</span>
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
          {own && (
            <button
              type="button"
              role="menuitemcheckbox"
              aria-checked={byHand}
              className="menu-item"
              onClick={() => setByHand(!byHand)}
            >
              <span className="menu-label">Choose load settings by hand</span>
              <span className={`switch ${byHand ? "on" : ""}`} aria-hidden="true" />
            </button>
          )}

          {submenu === "effort" && effort && (
            <div className="menu submenu" role="menu" aria-label={effortTitle}>
              <p className="menu-text">
                {onOff
                  ? "Thinking first gives better answers to hard questions, but takes longer."
                  : "Higher effort means more thinking before the answer. It takes longer."}
              </p>
              <Choice
                checked={auto}
                hint={<span className="menu-hint">Picks for each message</span>}
                onChoose={() => {
                  onSelectEffort("auto");
                  close();
                }}
              >
                Auto
              </Choice>
              {effort.levels.map((level) => (
                <Choice
                  key={level}
                  checked={level === effort.current}
                  hint={
                    level === fits?.level && !auto ? (
                      <span className="tag" title={fits.note || undefined}>
                        Suggested
                      </span>
                    ) : level === effort.standard ? (
                      <span className="tag">Standard</span>
                    ) : undefined
                  }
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
              {others.length > SEARCH_FROM && (
                <input
                  type="search"
                  className="input-line menu-search"
                  placeholder={`Search ${others.length} models`}
                  aria-label="Search models"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  // Digits and arrows to the side belong to the text here, not to the menu
                  onKeyDown={(e) => !["Escape", "ArrowDown", "ArrowUp", "Tab"].includes(e.key) && e.stopPropagation()}
                />
              )}
              {found.slice(0, SHOWN).map((m) => entry(m))}
              {found.length === 0 && <p className="menu-text">No model matches.</p>}
              {found.length > SHOWN && <p className="menu-text">{found.length - SHOWN} more. Type a part of the name.</p>}
              {others.some((m) => m.price) && (
                <p className="menu-text">Prices: a million tokens read / written, without taxes.</p>
              )}
            </div>
          )}
          {submenu === "source" && onSource && (
            <div className="menu submenu" role="menu" aria-label="Models from">
              {SOURCES.map(([id, name]) => (
                <Choice
                  key={id}
                  checked={id === source}
                  onChoose={() => {
                    if (id !== source) onSource(id);
                    close();
                  }}
                >
                  {name}
                </Choice>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
