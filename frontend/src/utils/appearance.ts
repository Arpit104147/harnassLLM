import { useEffect, useState } from "react";

export type ReadingWidth = "standard" | "wide";

export const VISUAL_FX_KEY = "harnass_visual_fx";
export const READING_WIDTH_KEY = "harnass_reading_width";
export const LIVE_TOK_SPEED_KEY = "harnass_live_tok_speed";
const EVENT_NAME = "harnass:appearance";

function notify(): void {
  window.dispatchEvent(new Event(EVENT_NAME));
}

export function getVisualEffects(): boolean {
  try {
    return window.localStorage.getItem(VISUAL_FX_KEY) !== "off";
  } catch {
    return true;
  }
}

export function setVisualEffects(enabled: boolean): void {
  try {
    window.localStorage.setItem(VISUAL_FX_KEY, enabled ? "on" : "off");
  } catch {
    // Ignore storage errors (private mode / quota).
  }
  document.documentElement.setAttribute("data-visuals", enabled ? "rich" : "calm");
  notify();
}

export function getReadingWidth(): ReadingWidth {
  try {
    return window.localStorage.getItem(READING_WIDTH_KEY) === "wide" ? "wide" : "standard";
  } catch {
    return "standard";
  }
}

export function setReadingWidth(width: ReadingWidth): void {
  try {
    window.localStorage.setItem(READING_WIDTH_KEY, width);
  } catch {
    // Ignore storage errors.
  }
  document.documentElement.setAttribute("data-width", width);
  notify();
}

/** Apply persisted appearance attributes before first React paint to avoid flicker. */
export function applyAppearance(): void {
  document.documentElement.setAttribute("data-visuals", getVisualEffects() ? "rich" : "calm");
  document.documentElement.setAttribute("data-width", getReadingWidth());
}

export function useVisualEffects(): [boolean, (enabled: boolean) => void] {
  const [enabled, setEnabled] = useState<boolean>(getVisualEffects);
  useEffect(() => {
    const sync = () => setEnabled(getVisualEffects());
    window.addEventListener(EVENT_NAME, sync);
    window.addEventListener("storage", sync);
    return () => {
      window.removeEventListener(EVENT_NAME, sync);
      window.removeEventListener("storage", sync);
    };
  }, []);
  return [enabled, setVisualEffects];
}

export function getLiveTokenSpeed(): boolean {
  try {
    return window.localStorage.getItem(LIVE_TOK_SPEED_KEY) === "on";
  } catch {
    return false;
  }
}

export function setLiveTokenSpeed(enabled: boolean): void {
  try {
    window.localStorage.setItem(LIVE_TOK_SPEED_KEY, enabled ? "on" : "off");
  } catch {
    // Ignore storage errors.
  }
  notify();
}

export function useLiveTokenSpeed(): [boolean, (enabled: boolean) => void] {
  const [enabled, setEnabled] = useState<boolean>(getLiveTokenSpeed);
  useEffect(() => {
    const sync = () => setEnabled(getLiveTokenSpeed());
    window.addEventListener(EVENT_NAME, sync);
    window.addEventListener("storage", sync);
    return () => {
      window.removeEventListener(EVENT_NAME, sync);
      window.removeEventListener("storage", sync);
    };
  }, []);
  return [enabled, setLiveTokenSpeed];
}

export function useReadingWidth(): [ReadingWidth, (width: ReadingWidth) => void] {
  const [width, setWidth] = useState<ReadingWidth>(getReadingWidth);
  useEffect(() => {
    const sync = () => setWidth(getReadingWidth());
    window.addEventListener(EVENT_NAME, sync);
    window.addEventListener("storage", sync);
    return () => {
      window.removeEventListener(EVENT_NAME, sync);
      window.removeEventListener("storage", sync);
    };
  }, []);
  return [width, setReadingWidth];
}
