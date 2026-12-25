import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./styles/theme.css";
import "./styles/app.css";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { App } from "./App";
import { applyAppearance } from "./utils/appearance";
import { openLinksOutside } from "./utils/links";
import { watchForProblems } from "./utils/problems";

watchForProblems();
openLinksOutside();

// Apply saved text size and contrast mode before first render
const savedSize = window.localStorage.getItem("harnass_text_size");
if (savedSize === "small" || savedSize === "default" || savedSize === "large") {
  document.documentElement.setAttribute("data-size", savedSize);
}
if (window.localStorage.getItem("harnass_contrast") === "high") {
  document.documentElement.setAttribute("data-contrast", "high");
}
applyAppearance();

// A new link typed into an open tab only changes what is after the "#", which loads nothing
window.addEventListener("hashchange", () => {
  if (new URLSearchParams(window.location.hash.slice(1)).has("token")) window.location.reload();
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ErrorBoundary title="The app">
      <App />
    </ErrorBoundary>
  </StrictMode>,
);
