import { useEffect, useState } from "react";

/** How the app looks. All of it is kept in this window's storage and set as attributes on the page. */
export const LOOK_IDS = ["rooms", "glass", "block", "blueprint", "paper", "journal", "graphite", "terminal"] as const;
export type Look = (typeof LOOK_IDS)[number];
export type ThemeChoice = "light" | "dark" | "system";
export type TextSize = "small" | "default" | "large";
export type ReadingWidth = "standard" | "wide";

export const LOOK_KEY = "harnass_look";
export const THEME_KEY = "harnass_theme";
export const TEXT_SIZE_KEY = "harnass_text_size";
export const CONTRAST_KEY = "harnass_contrast";
export const VISUAL_FX_KEY = "harnass_visual_fx";
export const READING_WIDTH_KEY = "harnass_reading_width";
export const LIVE_TOK_SPEED_KEY = "harnass_live_tok_speed";
const EVENT_NAME = "harnass:appearance";
const DARK = "(prefers-color-scheme: dark)";

function read<T extends string>(key: string, known: readonly T[], otherwise: T): T {
  try {
    const saved = window.localStorage.getItem(key) as T;
    return known.includes(saved) ? saved : otherwise;
  } catch {
    return otherwise;
  }
}

function write(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // Without storage (private window, no room) the choice only counts until the app closes
  }
  applyAppearance();
  window.dispatchEvent(new Event(EVENT_NAME));
}

/** The value of `get`, read again whenever the look changes here or in another window. */
function useAppearance<T>(get: () => T): T {
  const [value, setValue] = useState<T>(get);
  useEffect(() => {
    const sync = () => {
      applyAppearance();
      setValue(get());
    };
    const dark = window.matchMedia?.(DARK);
    window.addEventListener(EVENT_NAME, sync);
    window.addEventListener("storage", sync);
    dark?.addEventListener?.("change", sync);
    return () => {
      window.removeEventListener(EVENT_NAME, sync);
      window.removeEventListener("storage", sync);
      dark?.removeEventListener?.("change", sync);
    };
  }, [get]);
  return value;
}

export const getLook = (): Look => read(LOOK_KEY, LOOK_IDS, "rooms");
export const setLook = (look: Look): void => write(LOOK_KEY, look);
/** Whether somebody chose a design, or said that this one is fine */
export function isLookChosen(): boolean {
  try {
    return window.localStorage.getItem(LOOK_KEY) !== null;
  } catch {
    return true;
  }
}

export const getThemeChoice = (): ThemeChoice => read(THEME_KEY, ["light", "dark", "system"], "system");
export const setThemeChoice = (theme: ThemeChoice): void => write(THEME_KEY, theme);
/** What is really shown */
export function getTheme(): "light" | "dark" {
  const choice = getThemeChoice();
  if (choice !== "system") return choice;
  return window.matchMedia?.(DARK).matches ? "dark" : "light";
}

export const getTextSize = (): TextSize => read(TEXT_SIZE_KEY, ["small", "default", "large"], "default");
export const setTextSize = (size: TextSize): void => write(TEXT_SIZE_KEY, size);

export const getHighContrast = (): boolean => read(CONTRAST_KEY, ["high", "normal"], "normal") === "high";
export const setHighContrast = (on: boolean): void => write(CONTRAST_KEY, on ? "high" : "normal");

export const getVisualEffects = (): boolean => read(VISUAL_FX_KEY, ["on", "off"], "on") === "on";
export const setVisualEffects = (on: boolean): void => write(VISUAL_FX_KEY, on ? "on" : "off");

export const getReadingWidth = (): ReadingWidth => read(READING_WIDTH_KEY, ["standard", "wide"], "standard");
export const setReadingWidth = (width: ReadingWidth): void => write(READING_WIDTH_KEY, width);

export const getLiveTokenSpeed = (): boolean => read(LIVE_TOK_SPEED_KEY, ["on", "off"], "off") === "on";
export const setLiveTokenSpeed = (on: boolean): void => write(LIVE_TOK_SPEED_KEY, on ? "on" : "off");

/** Sets the attributes the styles listen to. Also runs before the first paint, so nothing flickers. */
export function applyAppearance(): void {
  const page = document.documentElement;
  page.setAttribute("data-look", getLook());
  page.setAttribute("data-theme", getTheme());
  page.setAttribute("data-size", getTextSize());
  page.setAttribute("data-visuals", getVisualEffects() ? "rich" : "calm");
  page.setAttribute("data-width", getReadingWidth());
  if (getHighContrast()) page.setAttribute("data-contrast", "high");
  else page.removeAttribute("data-contrast");
}

export const useLook = () => [useAppearance(getLook), setLook] as const;
export const useLookChosen = () => useAppearance(isLookChosen);
export const useTheme = () => useAppearance(getTheme);
export const useThemeChoice = () => [useAppearance(getThemeChoice), setThemeChoice] as const;
export const useTextSize = () => [useAppearance(getTextSize), setTextSize] as const;
export const useHighContrast = () => [useAppearance(getHighContrast), setHighContrast] as const;
export const useVisualEffects = () => [useAppearance(getVisualEffects), setVisualEffects] as const;
export const useReadingWidth = () => [useAppearance(getReadingWidth), setReadingWidth] as const;
export const useLiveTokenSpeed = () => [useAppearance(getLiveTokenSpeed), setLiveTokenSpeed] as const;
