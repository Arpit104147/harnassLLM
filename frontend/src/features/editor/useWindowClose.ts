import { useEffect, useState } from "react";

/**
 * While there is unsaved text, closing the window asks first. The app window asks with the app's
 * own question (`asked`); a browser only allows its own.
 */
export function useWindowClose(unsaved: boolean) {
  const [asked, setAsked] = useState(false);

  useEffect(() => {
    if (!unsaved) return;
    if (!window.__TAURI_INTERNALS__) {
      const warn = (e: BeforeUnloadEvent) => e.preventDefault();
      window.addEventListener("beforeunload", warn);
      return () => window.removeEventListener("beforeunload", warn);
    }
    let gone = false;
    let stop: (() => void) | undefined;
    void import("@tauri-apps/api/window").then(async ({ getCurrentWindow }) => {
      const unlisten = await getCurrentWindow().onCloseRequested((e) => {
        e.preventDefault();
        setAsked(true);
      });
      if (gone) unlisten();
      else stop = unlisten;
    });
    return () => {
      gone = true;
      stop?.();
    };
  }, [unsaved]);

  const closeWindow = async () => {
    const { getCurrentWindow } = await import("@tauri-apps/api/window");
    await getCurrentWindow().destroy();
  };

  return { asked, cancel: () => setAsked(false), closeWindow };
}
