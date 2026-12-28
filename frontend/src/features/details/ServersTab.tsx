import { useCallback, useEffect, useState } from "react";
import { ExternalLink, Play, RefreshCw, Search, Square } from "lucide-react";
import type { DevServerInfo, InspectResult } from "../../api/v049";
import type { Harness } from "../../state/useHarness";
import { emptied } from "../../utils/typedOn";

export function ServersTab({
  h,
  onPreviewUrl,
}: {
  h: Harness;
  onPreviewUrl?: (url: string, title: string) => void;
}) {
  const sessionId = h.activeSession?.id ?? "";
  const [servers, setServers] = useState<DevServerInfo[]>([]);
  const [command, setCommand] = useState("");
  const [logs, setLogs] = useState<Record<string, string>>({});
  const [inspect, setInspect] = useState<InspectResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  /** The list could not be read. It is asked for every few seconds, so this can go away by itself */
  const [away, setAway] = useState("");

  const refresh = useCallback(async () => {
    if (!h.client) return;
    try {
      setServers(await h.client.listServers(sessionId || undefined));
      setAway("");
    } catch (err) {
      setAway(err instanceof Error ? err.message : String(err));
    }
  }, [h.client, sessionId]);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 4000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const start = async () => {
    if (!h.client || !sessionId || !command.trim()) return;
    setBusy(true);
    setError("");
    try {
      const res = await h.client.startServer(sessionId, command.trim());
      setLogs((prev) => ({ ...prev, [res.server.id]: res.logs }));
      setCommand(emptied(command));
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const viewLogs = async (id: string) => {
    if (!h.client) return;
    try {
      const res = await h.client.serverLogs(id);
      setLogs((prev) => ({ ...prev, [id]: res.logs }));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const change = async (work: Promise<unknown> | undefined) => {
    let problem = "";
    try {
      await work;
    } catch (err) {
      problem = err instanceof Error ? err.message : String(err);
    }
    await refresh();
    setError(problem);
  };

  const runInspect = async (url: string) => {
    if (!h.client || !sessionId) return;
    setBusy(true);
    try {
      setInspect(await h.client.inspectLocalPage(sessionId, url));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="v049-servers-tab">
      <div className="v049-server-start">
        <input
          type="text"
          className="input-line"
          placeholder="e.g. npm run dev or python3 -m http.server 8000"
          aria-label="Dev server command"
          value={command}
          onChange={(e) => setCommand(e.target.value)}
        />
        <button
          type="button"
          className="btn small primary"
          disabled={busy || !sessionId || !command.trim()}
          onClick={() => void start()}
        >
          <Play size={13} /> Start
        </button>
      </div>
      <p className="hint">Up to 3 background servers. Stopped automatically when you delete this session or quit.</p>

      {(error || away) && <p className="error-text">{error || away}</p>}

      {servers.length === 0 ? (
        <p className="muted">No background dev servers running.</p>
      ) : (
        <ul className="plain-list v049-server-list">
          {servers.map((srv) => (
            <li key={srv.id} className="v049-server-card">
              <div className="field-row">
                <span className={`v049-dot ${srv.running ? "on" : "off"}`} />
                <code className="list-row-text">{srv.command}</code>
                {srv.port && <span className="tag">:{srv.port}</span>}
              </div>
              <div className="field-row wrap">
                <button type="button" className="btn small plain" onClick={() => void viewLogs(srv.id)}>
                  Logs
                </button>
                {srv.url && onPreviewUrl && (
                  <button
                    type="button"
                    className="btn small"
                    onClick={() => onPreviewUrl(srv.url, `Preview :${srv.port ?? ""}`)}
                  >
                    <ExternalLink size={12} /> Preview
                  </button>
                )}
                {srv.url && (
                  <button type="button" className="btn small plain" onClick={() => void runInspect(srv.url)}>
                    <Search size={12} /> Inspect
                  </button>
                )}
                <button
                  type="button"
                  className="ghost-btn"
                  aria-label="Restart server"
                  onClick={() => void change(h.client?.restartServer(srv.id))}
                >
                  <RefreshCw size={13} />
                </button>
                <button
                  type="button"
                  className="ghost-btn"
                  aria-label="Stop server"
                  onClick={() => void change(h.client?.stopServer(srv.id))}
                >
                  <Square size={13} />
                </button>
              </div>
              {logs[srv.id] && <pre className="v049-server-logs">{logs[srv.id]}</pre>}
            </li>
          ))}
        </ul>
      )}

      {inspect && (
        <section className="v049-inspect-box" aria-label="Localhost inspection result">
          <strong>
            {inspect.title || inspect.url} ({inspect.tier}, HTTP {inspect.status_code ?? "?"})
          </strong>
          {inspect.error && <p className="error-text">{inspect.error}</p>}
          {inspect.summary && <p className="hint">{inspect.summary}</p>}
          {inspect.console_errors.length > 0 && (
            <div className="error-text">Errors: {inspect.console_errors.join("; ")}</div>
          )}
          {inspect.failed_assets.length > 0 && (
            <div className="muted">Failed assets: {inspect.failed_assets.join(", ")}</div>
          )}
        </section>
      )}
    </div>
  );
}
