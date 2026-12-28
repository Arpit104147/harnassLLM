import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./styles/fonts.css";
import "./styles/theme.css";
import "./styles/looks.css";
import "./styles/app.css";
import "./styles/frame.css";
import "./styles/forms.css";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { App } from "./App";
import { applyAppearance } from "./utils/appearance";
import { openLinksOutside } from "./utils/links";
import { watchForProblems } from "./utils/problems";

watchForProblems();
openLinksOutside();

// Before the first paint, so nothing flickers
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
