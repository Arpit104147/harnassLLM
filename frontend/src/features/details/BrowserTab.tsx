import { useCallback, useEffect, useState } from "react";
import { Square } from "lucide-react";
import type { BrowserState } from "../../api/client";
import type { Harness } from "../../state/useHarness";

/** The latest picture the browser took. It is loaded like a picture sent with a message. */
function Screenshot({ h, sessionId, id }: { h: Harness; sessionId: string; id: string }) {
  const [url, setUrl] = useState("");
  useEffect(() => {
    let made = "";
    let mounted = true;
    void h.client
      ?.readAttachment(sessionId, id)
      .then((blob) => {
        if (!mounted) return;
        made = URL.createObjectURL(blob);
        setUrl(made);
      })
      .catch(() => {});
    return () => {
      mounted = false;
      if (made) URL.revokeObjectURL(made);
    };
  }, [h.client, sessionId, id]);
  if (!url) return null;
  return (
    <a className="browser-shot" href={url} target="_blank" rel="noreferrer" title="Open the picture">
      <img src={url} alt="The latest screenshot of the browser" />
    </a>
  );
}

/** What the model did in its hidden browser, in order, with what came back. */
export function BrowserTab({ h }: { h: Harness }) {
  const sessionId = h.activeSession?.id ?? "";
  const [state, setState] = useState<BrowserState | null>(null);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    if (!h.client || !sessionId) return;
    try {
      setState(await h.client.browserState(sessionId));
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [h.client, sessionId]);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 3000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const close = async () => {
    if (!h.client || !sessionId) return;
    try {
      setState(await h.client.closeBrowser(sessionId));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  if (!state) return error ? <p className="error-text">{error}</p> : <p className="hint">Loading.</p>;
  const steps = [...state.steps].reverse();
  return (
    <div className="v049-servers-tab">
      {!state.available && (
        <p className="hint">No browser was found. Install Chrome, Chromium, Edge or Brave to let the model use one.</p>
      )}
      {state.available && !state.enabled && (
        <p className="hint">The model cannot use a browser. Switch it on in Settings, under “Let the model use a browser”.</p>
      )}
      <div className="field-row">
        <span className={`v049-dot ${state.running ? "on" : "off"}`} aria-hidden="true" />
        <span className="list-row-text">
          {state.running ? "The browser is open" : "No browser is open"}
        </span>
        {state.running && (
          <button type="button" className="btn small plain" onClick={() => void close()}>
            <Square size={12} /> Close the browser
          </button>
        )}
      </div>
      <p className="hint">
        Hidden, with an empty profile and no internet. It reaches only this project and the dev servers you started.
      </p>
      {error && <p className="error-text">{error}</p>}
      {state.tabs.length > 0 && (
        <ul className="plain-list" aria-label="Open tabs">
          {state.tabs.map((tab, index) => (
            <li key={index} className="list-row">
              <span className="list-row-text" title={tab.url}>
                {tab.title || tab.url}
              </span>
              {tab.current && <span className="tag">shown</span>}
            </li>
          ))}
        </ul>
      )}
      {state.verdict && (
        <section aria-label="Checks of finished work">
          <h3 className="list-label">Checks of finished work</h3>
          <pre className={`v049-server-logs ${/^Checked in the browser: \d+ problem/.test(state.verdict) ? "browser-failed" : ""}`}>{state.verdict}</pre>
        </section>
      )}
      {state.screenshot_id && (
        <section aria-label="Latest screenshot">
          <h3 className="list-label">Latest screenshot</h3>
          <Screenshot key={state.screenshot_id} h={h} sessionId={sessionId} id={state.screenshot_id} />
        </section>
      )}
      {state.checks.length > 0 && (
        <section aria-label="Checks and measurements">
          <h3 className="list-label">Checks and measurements</h3>
          {state.checks.map((check, index) => (
            <pre key={index} className={`v049-server-logs ${check.startsWith("FAILED") ? "browser-failed" : ""}`}>
              {check}
            </pre>
          ))}
        </section>
      )}
      {state.console.length > 0 && (
        <section aria-label="Console">
          <h3 className="list-label">Console</h3>
          <pre className="v049-server-logs">{state.console.join("\n")}</pre>
        </section>
      )}
      {(state.network ?? []).length > 0 && (
        <section aria-label="Failed requests">
          <h3 className="list-label">Failed requests</h3>
          <pre className="v049-server-logs">{(state.network ?? []).join("\n")}</pre>
        </section>
      )}
      <section aria-label="What the model did">
        <h3 className="list-label">What the model did{steps.length > 1 ? ", the last step first" : ""}</h3>
        {steps.length === 0 ? (
          <p className="muted">Nothing yet.</p>
        ) : (
          <ol className="plain-list v049-server-list" reversed>
            {steps.map((step) => (
              <li key={step.number} className="v049-server-card">
                <div className="field-row">
                  <strong>{step.action}</strong>
                  {step.detail && (
                    <code className="list-row-text" title={step.detail}>
                      {step.detail}
                    </code>
                  )}
                  <span className="grow" />
                  {!step.ok && <span className="tag err">failed</span>}
                </div>
                {step.said && <span className="hint">{step.said}</span>}
              </li>
            ))}
          </ol>
        )}
      </section>
    </div>
  );
}
