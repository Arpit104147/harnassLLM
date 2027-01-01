import { useCallback, useEffect, useState } from "react";
import { ExternalLink, Play, RefreshCw, Search, Square } from "lucide-react";
import type { DevServerInfo, InspectResult } from "../../api/v049";
import type { Harness } from "../../state/useHarness";
import { emptied } from "../../utils/typedOn";

/** Servers that the app did not start. The user says which ports the pages of this project may reach. */
function AllowedPorts({ h, sessionId }: { h: Harness; sessionId: string }) {
  const [ports, setPorts] = useState<number[]>([]);
  const [typed, setTyped] = useState("");
  const [error, setError] = useState("");

  const change = useCallback(async (work: Promise<{ ports: number[] }> | undefined) => {
    try {
      const now = await work;
      if (now) setPorts(now.ports);
      setError("");
      return true;
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      return false;
    }
  }, []);

  useEffect(() => {
    if (sessionId) void change(h.client?.allowedPorts(sessionId));
  }, [h.client, sessionId, change]);

  const port = /^\d{1,5}$/.test(typed.trim()) ? Number(typed) : 0;
  const allow = async () => {
    if (await change(h.client?.allowPort(sessionId, port))) setTyped(emptied(typed));
  };
  return (
    <section className="v049-servers-tab" aria-label="Servers you started yourself">
      <h3 className="list-label">Servers you started yourself</h3>
      <p className="hint">
        Pages that the model opens reach only the servers of their own chat. To let them reach another one, such as a server from
        your own terminal or from another chat, allow its port. That counts for all chats of this project, until you close the app.
      </p>
      <form
        className="v049-server-start"
        onSubmit={(e) => {
          e.preventDefault();
          if (port >= 1 && port <= 65535) void allow();
        }}
      >
        <input
          type="text"
          inputMode="numeric"
          className="input-line"
          placeholder="e.g. 3000"
          aria-label="Port to allow"
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
        />
        <button type="submit" className="btn small" disabled={!sessionId || port < 1 || port > 65535}>
          Allow
        </button>
      </form>
      {error && <p className="error-text">{error}</p>}
      {ports.length > 0 && (
        <ul className="plain-list" aria-label="Allowed ports">
          {ports.map((allowed) => (
            <li key={allowed} className="list-row">
              <span className="list-row-text">Port {allowed}</span>
              <button
                type="button"
                className="btn small plain"
                aria-label={`Take back port ${allowed}`}
                onClick={() => void change(h.client?.takeBackPort(sessionId, allowed))}
              >
                Take back
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** Whether there is a page of this server to look at */
const reachable = (srv: DevServerInfo) => srv.url !== "" && srv.running && !srv.port_taken;

/** How a server stands that runs no more, in words beside the dot */
const ended = (srv: DevServerInfo) => (srv.exit_code ? `ended with code ${srv.exit_code}` : "ended");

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
                {!srv.running && <span className="tag">{ended(srv)}</span>}
              </div>
              {srv.running && srv.port_taken && (
                <p className="hint warn-text">
                  Another program answers at port {srv.port}, so the pages of this chat do not reach it. Let this server use another
                  port. Or allow the port below if that program is the right one.
                </p>
              )}
              <div className="field-row wrap">
                <button type="button" className="btn small plain" onClick={() => void viewLogs(srv.id)}>
                  Logs
                </button>
                {reachable(srv) && onPreviewUrl && (
                  <button
                    type="button"
                    className="btn small"
                    onClick={() => onPreviewUrl(srv.url, `Preview :${srv.port ?? ""}`)}
                  >
                    <ExternalLink size={12} /> Preview
                  </button>
                )}
                {reachable(srv) && (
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
      <AllowedPorts key={sessionId} h={h} sessionId={sessionId} />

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
