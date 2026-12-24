import { noteProblem } from "./problems";

/**
 * The app's own window never leaves the app, and does nothing with a link to a web page. So all
 * of them are handed to the user's browser. In a browser this is not needed.
 */
export function openLinksOutside(): void {
  document.addEventListener("click", (e) => {
    const link = e.target instanceof Element ? e.target.closest<HTMLAnchorElement>('a[target="_blank"]') : null;
    if (!link || e.defaultPrevented || !window.__TAURI_INTERNALS__) return;
    e.preventDefault();
    void import("@tauri-apps/api/core")
      .then(({ invoke }) => invoke("open_link", { url: link.href }))
      .catch((err) => noteProblem("A link", err));
  });
}
