import { useEffect, useMemo, useRef, useState } from "react";
import { RefreshCw, X } from "lucide-react";
import type {
  ArchivesResponse,
  GraphViewResponse,
  RolloverMode,
  ScratchListResponse,
  SessionInfo,
  TelemetryEventData,
  TextSliceResponse,
  WorklogResponse,
} from "../api/client";
import { ErrorBoundary } from "./ErrorBoundary";

export type DrawerTab =
  | "tokens"
  | "worklog"
  | "graph"
  | "archives"
  | "terminal";

interface ContextDrawerProps {
  open: boolean;
  activeTab: DrawerTab;
  onSelectTab: (tab: DrawerTab) => void;
  onClose: () => void;
  session: SessionInfo | null;
  telemetry: TelemetryEventData | null;
  worklogData: WorklogResponse | null;
  graphData: GraphViewResponse | null;
  archivesData: ArchivesResponse | null;
  scratchData: ScratchListResponse | null;
  terminalHistory: string[];
  modelOptions: string[];
  onRefreshWorklog: () => void;
  onRefreshGraph: () => void;
  onRefreshArchives: () => void;
  onReadArchiveChunk: (name: string) => Promise<TextSliceResponse>;
  onReadScratchFile: (name: string) => Promise<TextSliceResponse>;
  onCheckpoint: () => void;
  onCompress: () => void;
  onChangeRolloverMode: (mode: RolloverMode) => void;
  onHandoffModel: (modelId: string) => void;
  onRunTerminalCommand: (cmd: string) => Promise<void>;
}

function GraphSvgMap({ overview }: { overview: string }) {
  const hubs = useMemo(() => {
    const rows: { label: string; meta: string }[] = [];
    for (const line of overview.split(/\r?\n/)) {
      const m = line.match(/^\d+\.\s+`([^`]+)`\s*\(([^)]+)\)/);
      if (m) rows.push({ label: m[1], meta: m[2] });
      if (rows.length >= 6) break;
    }
    return rows;
  }, [overview]);

  if (hubs.length === 0) return null;

  const cx = 180;
  const cy = 96;
  const radius = 64;

  return (
    <svg
      viewBox="0 0 360 192"
      style={{
        width: "100%",
        height: 180,
        border: "1px solid var(--border-hairline)",
        borderRadius: 8,
        background: "var(--bg-elevated)",
        marginBottom: 10,
      }}
      aria-label="Graphify AST Hub Map"
    >
      <circle cx={cx} cy={cy} r={14} fill="var(--accent-subtle)" stroke="var(--accent)" />
      <text
        x={cx}
        y={cy + 3}
        textAnchor="middle"
        fontSize="10"
        fill="var(--text-primary)"
        fontFamily="JetBrains Mono, monospace"
      >
        AST
      </text>
      {hubs.map((hub, idx) => {
        const angle = (idx / hubs.length) * Math.PI * 2 - Math.PI / 2;
        const x = cx + Math.cos(angle) * (radius + 42);
        const y = cy + Math.sin(angle) * radius;
        return (
          <g key={hub.label}>
            <line
              x1={cx}
              y1={cy}
              x2={x}
              y2={y}
              stroke="var(--border-strong)"
              strokeWidth="1"
            />
            <rect
              x={x - 52}
              y={y - 12}
              width={104}
              height={24}
              rx={5}
              fill="var(--bg-surface)"
              stroke="var(--border-hairline)"
            />
            <text
              x={x}
              y={y + 4}
              textAnchor="middle"
              fontSize="9.5"
              fill="var(--text-primary)"
              fontFamily="JetBrains Mono, monospace"
            >
              {hub.label.slice(0, 15)}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

function XtermPtyView({
  history,
  onRunCommand,
}: {
  history: string[];
  onRunCommand: (cmd: string) => Promise<void>;
}) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const termRef = useRef<{ write: (data: string) => void; dispose: () => void } | null>(
    null,
  );
  const writtenLenRef = useRef(0);
  const [cmd, setCmd] = useState("");
  const [running, setRunning] = useState(false);

  useEffect(() => {
    let disposed = false;
    let fitCleanup: (() => void) | undefined;

    async function initTerm() {
      if (!containerRef.current) return;
      try {
        const [{ Terminal }, { FitAddon }] = await Promise.all([
          import("@xterm/xterm"),
          import("@xterm/addon-fit"),
        ]);
        await import("@xterm/xterm/css/xterm.css");
        if (disposed || !containerRef.current) return;
        const term = new Terminal({
          fontFamily: "JetBrains Mono, Ubuntu Mono, monospace",
          fontSize: 12,
          convertEol: true,
          disableStdin: true,
          theme: {
            background: "#161614",
            foreground: "#eceae4",
            cursor: "#c96a42",
          },
          rows: 16,
        });
        const fit = new FitAddon();
        term.loadAddon(fit);
        term.open(containerRef.current);
        fit.fit();
        termRef.current = term;
        for (const chunk of history) {
          term.write(chunk + "\r\n");
        }
        writtenLenRef.current = history.length;

        const onResize = () => fit.fit();
        window.addEventListener("resize", onResize);
        fitCleanup = () => window.removeEventListener("resize", onResize);
      } catch {
        // Fallback silently to plain <pre> log below if DOM lacks canvas (e.g. jsdom)
      }
    }
    void initTerm();
    return () => {
      disposed = true;
      fitCleanup?.();
      termRef.current?.dispose();
      termRef.current = null;
      writtenLenRef.current = 0;
    };
  }, []);

  useEffect(() => {
    const term = termRef.current;
    if (!term) return;
    while (writtenLenRef.current < history.length) {
      term.write(history[writtenLenRef.current] + "\r\n");
      writtenLenRef.current += 1;
    }
  }, [history]);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      <div
        ref={containerRef}
        style={{
          minHeight: 240,
          borderRadius: 6,
          overflow: "hidden",
          border: "1px solid var(--border-hairline)",
          background: "#161614",
          color: "#eceae4",
          padding: 4,
        }}
      >
        {termRef.current === null && history.length > 0 && (
          <pre
            className="mono"
            style={{
              margin: 0,
              padding: 6,
              fontSize: 11.5,
              whiteSpace: "pre-wrap",
            }}
          >
            {history.join("\n")}
          </pre>
        )}
      </div>

      <form
        style={{ display: "flex", gap: 6 }}
        onSubmit={(e) => {
          e.preventDefault();
          const trimmed = cmd.trim();
          if (!trimmed || running) return;
          setRunning(true);
          setCmd("");
          void onRunCommand(trimmed).finally(() => setRunning(false));
        }}
      >
        <input
          type="text"
          className="input-line mono"
          placeholder="Run workspace cmd (follows active Term policy)..."
          value={cmd}
          onChange={(e) => setCmd(e.target.value)}
        />
        <button type="submit" className="icon-btn primary" disabled={running}>
          {running ? "..." : "Run"}
        </button>
      </form>
    </div>
  );
}

export function ContextDrawer({
  open,
  activeTab,
  onSelectTab,
  onClose,
  session,
  telemetry,
  worklogData,
  graphData,
  archivesData,
  scratchData,
  terminalHistory,
  modelOptions,
  onRefreshWorklog,
  onRefreshGraph,
  onRefreshArchives,
  onReadArchiveChunk,
  onReadScratchFile,
  onCheckpoint,
  onCompress,
  onChangeRolloverMode,
  onHandoffModel,
  onRunTerminalCommand,
}: ContextDrawerProps) {
  const [slicePreview, setSlicePreview] = useState<TextSliceResponse | null>(
    null,
  );
  const [sliceError, setSliceError] = useState<string>("");
  const [handoffTarget, setHandoffTarget] = useState(
    session?.active_model_id || modelOptions[0] || "",
  );

  useEffect(() => {
    setHandoffTarget(session?.active_model_id || modelOptions[0] || "");
  }, [session?.active_model_id, modelOptions]);

  useEffect(() => {
    setSlicePreview(null);
    setSliceError("");
  }, [session?.id]);

  if (!open) return null;

  return (
    <aside className="drawer" aria-label="Context and Telemetry Drawer">
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          padding: "8px 10px 0",
        }}
      >
        <span className="section-label">Inspector</span>
        <button
          type="button"
          className="icon-btn"
          onClick={onClose}
          aria-label="Close drawer"
        >
          <X size={13} />
        </button>
      </div>

      <div className="drawer-tabs" role="tablist">
        {(
          [
            ["tokens", "Tokens"],
            ["worklog", "Worklog"],
            ["graph", "Graph"],
            ["archives", "Archives"],
            ["terminal", "Terminal"],
          ] as const
        ).map(([id, label]) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={activeTab === id}
            className={`drawer-tab ${activeTab === id ? "active" : ""}`}
            onClick={() => onSelectTab(id)}
          >
            {label}
          </button>
        ))}
      </div>

      <div className="drawer-body">
        {activeTab === "tokens" && (
          <ErrorBoundary title="Tokens">
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              <div className="hairline-row">
                <div className="hairline-row-body" style={{ borderTop: "none" }}>
                  <div>
                    Hot Estimate:{" "}
                    <strong>
                      {telemetry?.hot_tokens_estimate ?? session?.last_prompt_tokens ?? 0}
                    </strong>{" "}
                    / {telemetry?.soft_token_cap ?? 10000} cap
                  </div>
                  <div>
                    Engine Ctx:{" "}
                    <strong>{telemetry?.engine_context_length ?? "unknown"}</strong>
                  </div>
                  <div>
                    KV Cache: <strong>{telemetry?.kv_cache_status ?? "Cold"}</strong>
                  </div>
                  <div>
                    TTFT: <strong>{telemetry?.ttft_ms ?? "-"} ms</strong>
                  </div>
                  <div>
                    Prefill: <strong>{telemetry?.prefill_tok_s ?? "-"} tok/s</strong> ·
                    Gen: <strong>{telemetry?.gen_tok_s ?? "-"} tok/s</strong>
                  </div>
                  {(telemetry?.thinking_tokens ?? 0) > 0 && (
                    <div>
                      Last Think:{" "}
                      <strong>{telemetry?.thinking_tokens?.toLocaleString()} tok</strong>
                    </div>
                  )}
                </div>
              </div>

              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                <button
                  type="button"
                  className="icon-btn primary"
                  onClick={onCheckpoint}
                >
                  Checkpoint (~1.5k)
                </button>
                <button type="button" className="icon-btn" onClick={onCompress}>
                  Compress (~2.8k)
                </button>
              </div>

              <div>
                <div className="section-label" style={{ marginBottom: 4 }}>
                  Auto Rollover Policy
                </div>
                <select
                  className="input-line"
                  value={session?.rollover_mode ?? "auto"}
                  onChange={(e) =>
                    onChangeRolloverMode(e.target.value as RolloverMode)
                  }
                >
                  <option value="auto">Auto-Rollover at 10k cap</option>
                  <option value="ask">Ask before compressing</option>
                  <option value="off">Manual only (Off)</option>
                </select>
              </div>
            </div>
          </ErrorBoundary>
        )}

        {activeTab === "worklog" && (
          <ErrorBoundary title="Worklog">
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                }}
              >
                <span className="section-label">Model Handoff</span>
                <button
                  type="button"
                  className="icon-btn"
                  onClick={onRefreshWorklog}
                >
                  <RefreshCw size={12} />
                  Refresh
                </button>
              </div>

              <div style={{ display: "flex", gap: 6 }}>
                <select
                  className="input-line mono"
                  style={{ fontSize: 11.5 }}
                  value={handoffTarget || session?.active_model_id || ""}
                  onChange={(e) => setHandoffTarget(e.target.value)}
                >
                  {modelOptions.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className="icon-btn primary"
                  onClick={() => {
                    if (handoffTarget) onHandoffModel(handoffTarget);
                  }}
                >
                  Hand Off
                </button>
              </div>

              <div>
                <div className="section-label" style={{ marginBottom: 4 }}>
                  HANDOFF.md
                </div>
                <pre
                  className="hairline-row-body mono"
                  style={{ border: "1px solid var(--border-hairline)", borderRadius: 6 }}
                >
                  {worklogData?.handoff || "(empty)"}
                </pre>
              </div>

              <div>
                <div className="section-label" style={{ marginBottom: 4 }}>
                  WORKLOG.md
                </div>
                <pre
                  className="hairline-row-body mono"
                  style={{ border: "1px solid var(--border-hairline)", borderRadius: 6 }}
                >
                  {worklogData?.worklog || "(no steps recorded yet)"}
                </pre>
              </div>
            </div>
          </ErrorBoundary>
        )}

        {activeTab === "graph" && (
          <ErrorBoundary title="Graphify Repo Map">
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                }}
              >
                <span className="pill mono">
                  {graphData?.build.status ?? "not indexed"} ·{" "}
                  {graphData?.build.nodes_count ?? 0} nodes
                </span>
                <button
                  type="button"
                  className="icon-btn"
                  onClick={onRefreshGraph}
                >
                  <RefreshCw size={12} />
                  Refresh AST
                </button>
              </div>
              {graphData?.overview && <GraphSvgMap overview={graphData.overview} />}
              {graphData?.stats && (
                <pre
                  className="hairline-row-body mono"
                  style={{ border: "1px solid var(--border-hairline)", borderRadius: 6 }}
                >
                  {graphData.stats}
                </pre>
              )}
              <pre
                className="hairline-row-body mono"
                style={{ border: "1px solid var(--border-hairline)", borderRadius: 6 }}
              >
                {graphData?.overview || graphData?.build.message || "(no graph)"}
              </pre>
            </div>
          </ErrorBoundary>
        )}

        {activeTab === "archives" && (
          <ErrorBoundary title="Archives & Scratch">
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                }}
              >
                <span className="section-label">Archived Chunks (FTS5)</span>
                <button
                  type="button"
                  className="icon-btn"
                  onClick={onRefreshArchives}
                >
                  <RefreshCw size={12} />
                </button>
              </div>

              {!archivesData?.chunks.length ? (
                <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  No archived chunks yet.
                </div>
              ) : (
                archivesData.chunks.map((ch) => (
                  <button
                    key={ch.chunk_name}
                    type="button"
                    className="hairline-row-btn"
                    style={{
                      border: "1px solid var(--border-hairline)",
                      borderRadius: 6,
                      background: "var(--bg-elevated)",
                    }}
                    onClick={() => {
                      setSliceError("");
                      void onReadArchiveChunk(ch.chunk_name)
                        .then(setSlicePreview)
                        .catch((err) =>
                          setSliceError(
                            err instanceof Error ? err.message : "Failed to read archive chunk.",
                          ),
                        );
                    }}
                  >
                    <span className="mono">{ch.chunk_name}</span>
                    <span className="pill">{ch.line_count}L</span>
                  </button>
                ))
              )}

              <span className="section-label" style={{ marginTop: 4 }}>
                Scratch Logs (.harness/scratch/)
              </span>
              {!scratchData?.files.length ? (
                <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  No offloaded scratch logs yet.
                </div>
              ) : (
                scratchData.files.map((sf) => (
                  <button
                    key={sf.name}
                    type="button"
                    className="hairline-row-btn"
                    style={{
                      border: "1px solid var(--border-hairline)",
                      borderRadius: 6,
                      background: "var(--bg-elevated)",
                    }}
                    onClick={() => {
                      setSliceError("");
                      void onReadScratchFile(sf.name)
                        .then(setSlicePreview)
                        .catch((err) =>
                          setSliceError(
                            err instanceof Error ? err.message : "Failed to read scratch log.",
                          ),
                        );
                    }}
                  >
                    <span className="mono">{sf.name}</span>
                    <span className="pill">{sf.line_count}L</span>
                  </button>
                ))
              )}

              {sliceError && (
                <div style={{ fontSize: 12, color: "var(--err)" }}>{sliceError}</div>
              )}

              {slicePreview && (
                <div>
                  <div className="section-label" style={{ marginBottom: 4 }}>
                    {slicePreview.name} (L{slicePreview.start_line}–
                    {slicePreview.end_line} / {slicePreview.total_lines})
                  </div>
                  <pre
                    className="hairline-row-body mono"
                    style={{
                      border: "1px solid var(--border-hairline)",
                      borderRadius: 6,
                    }}
                  >
                    {slicePreview.content}
                  </pre>
                </div>
              )}
            </div>
          </ErrorBoundary>
        )}

        {activeTab === "terminal" && (
          <ErrorBoundary title="PTY Terminal">
            <XtermPtyView
              history={terminalHistory}
              onRunCommand={onRunTerminalCommand}
            />
          </ErrorBoundary>
        )}
      </div>
    </aside>
  );
}
