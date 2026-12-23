import { useCallback, useSyncExternalStore } from "react";

const listeners = new Set<() => void>();
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

/** A switch of the app that stays as it was left, shared by every screen that shows it. */
export function useStored(name: string): [boolean, (on: boolean) => void] {
  const key = `harnass_${name}`;
  const on = useSyncExternalStore(subscribe, () => window.localStorage.getItem(key) === "1");
  const set = useCallback(
    (next: boolean) => {
      window.localStorage.setItem(key, next ? "1" : "0");
      listeners.forEach((listener) => listener());
    },
    [key],
  );
  return [on, set];
}
