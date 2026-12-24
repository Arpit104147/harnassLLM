import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./styles/theme.css";
import "./styles/app.css";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { App } from "./App";
import { openLinksOutside } from "./utils/links";
import { watchForProblems } from "./utils/problems";

watchForProblems();
openLinksOutside();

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
