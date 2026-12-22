import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./styles/theme.css";
import "./styles/app.css";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { App } from "./App";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ErrorBoundary title="The app">
      <App />
    </ErrorBoundary>
  </StrictMode>,
);
