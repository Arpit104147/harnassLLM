import { type ReactNode, useEffect, useState } from "react";
import {
  Archive,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  FileDiff,
  FilePen,
  Gauge,
  Globe,
  GitBranch,
  ListChecks,
  Map as MapIcon,
  NotebookPen,
  RefreshCw,
  RotateCcw,
  Server,
  SquareTerminal,
  X,
} from "lucide-react";
import type { CloudSpending, CloudUse, LoadedModelInfo, TextSliceResponse } from "../../api/client";
import { ErrorBoundary } from "../../components/ErrorBoundary";
import { Field } from "../../components/Field";
import type { AppMode, Harness, InspectorTab } from "../../state/useHarness";
import { costWords } from "../../utils/cloudKeys";
import { saveTextFile } from "../../utils/exportChat";
import { editOf, formatDuration, formatSpeed, readableMessages, readDiff } from "../../utils/describe";
import { contextUse, ownLimit } from "../../utils/models";
import { DiffView } from "../conversation/DiffView";
import { Markdown } from "../conversation/Markdown";
import { AgentsPanel } from "../job/AgentsPanel";
import { JobPanel } from "../job/JobPanel";
import { SHORTENING_CHOICES, type Shortening, shorteningHint, shorteningOfChat, shorteningSettings } from "../settings/shortening";
import { Requirements } from "../job/Requirements";
import { BrowserTab } from "./BrowserTab";
import { GitTab } from "./GitTab";
import { ProjectMap } from "./ProjectMap";
import { ServersTab } from "./ServersTab";
import { SmallMistakes } from "./SmallMistakes";
import { Terminal } from "./Terminal";

/** What the work needs first, then what the app keeps about the conversation */
const TABS: [InspectorTab, string, AppMode[], typeof Gauge][] = [
  ["tasks", "Tasks", ["code"], ListChecks],
  ["changes", "Changes", ["code"], FileDiff],
  ["git", "Git", ["code"], GitBranch],
  ["terminal", "Terminal", ["code"], SquareTerminal],
  ["servers", "Servers", ["code"], Server],
  ["browser", "Browser", ["code"], Globe],
  ["context", "Context", ["chat", "code"], Gauge],
  ["notes", "Notes", ["code"], NotebookPen],
  ["archive", "Archive", ["chat", "code"], Archive],
  ["map", "Map", ["code"], MapIcon],
];

const CACHE_WORDS = {
  Warm: "Reused the earlier reading",
  "Re-prefilled": "Read again from the start",
  Cold: "Not read yet",
} as const;

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="fact">
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

/** What the services on the internet took, counted by the app */
function Costs({ use, model }: { use: CloudUse; model: LoadedModelInfo | null }) {
  const service = model?.service ?? "the service";
  const words = (part: CloudSpending) =>
    costWords(part, model?.price?.currency) + (part.unpriced ? (costWords(part) ? " and more" : "Not known") : "") || "Nothing yet";
  const { chat } = use;
  return (
    <section className="costs" aria-label="What it costs">
      <strong>What it costs</strong>
      <dl className="facts">
        <Fact label="This chat">{words(chat)}</Fact>
        <Fact label="Today">{words(use.today)}</Fact>
        <Fact label="This month">{words(use.month)}</Fact>
        <Fact label="Read in this chat">{chat.read_tokens.toLocaleString()} tokens</Fact>
        {chat.cached_tokens > 0 && (
          <Fact label="Read again, for less">{chat.cached_tokens.toLocaleString()} of them</Fact>
        )}
        <Fact label="Written in this chat">{chat.written_tokens.toLocaleString()} tokens</Fact>
      </dl>
      <p className="hint">
        {use.month.unpriced && !model?.price
          ? `${service[0].toUpperCase()}${service.slice(1)} does not publish its prices in a way the app can read, so only the tokens are counted here.`
          : `Counted by the app from the prices of ${service}, without tax. Its own page has the exact amount.`}
      </p>
    </section>
  );
}

/** Saves what the chat used and cost, for comparing models and runs */
function UsageExport({ h }: { h: Harness }) {
  const [said, setSaid] = useState("");
  const session = h.activeSession;
  const save = (format: "json" | "csv") => async () => {
    if (!session || !h.client) return;
    setSaid("");
    try {
      const text = await h.client.usageExport(session.id, format);
      saveTextFile(`usage-${session.id}.${format}`, text, format === "csv" ? "text/csv;charset=utf-8" : "application/json");
    } catch {
      setSaid("The usage could not be saved. Try again.");
    }
  };
  return (
    <div>
      <div className="field-row">
        <button type="button" className="btn" disabled={!session} aria-describedby="about-usage" onClick={save("json")}>
          Export usage
        </button>
        <button type="button" className="btn" disabled={!session} aria-label="Export usage as CSV" onClick={save("csv")}>
          As CSV
        </button>
      </div>
      <p className="hint" id="about-usage">
        Tokens, requests, tests, changed files and cost of this chat. Each number says whether the server reported it
        or the app estimated it.
      </p>
      <span role="status">{said}</span>
    </div>
  );
}

interface LimitActions {
  /** Opens the setting for how long a chat may get */
  onChatLimit?: () => void;
  /** Opens the window that sets how much the model can hold. Missing when another program runs the model */
  onModelContext?: () => void;
}

const SHORTEN_ACTIONS = [
  ["archive", "Archive older", "Save older messages to disk without a summary."],
  ["fast-compress", "Fast compress", "The app summarizes older messages without calling the model."],
  ["compress", "Smart compress", "The model summarizes older messages and keeps the latest exchange."],
  ["checkpoint", "Start the next task fresh", "Archive the entire chat and start without a summary."],
] as const;

function ContextTab({ h, onChatLimit, onModelContext }: { h: Harness } & LimitActions) {
  const { telemetry: t, activeSession: session, modelContext, longFrom } = h;
  const use = contextUse(t, longFrom);
  const own = h.settings ? ownLimit(h.settings, h.model, session) : longFrom;
  const busy = h.live !== null;
  const away = Boolean(h.model?.service); // how fast a service reads, and what it remembers, is not known here
  // A chat without its own style shortens as the settings say
  const shortening = shorteningOfChat(session, h.settings);
  const timing = t?.timing;
  const speed = (tokens?: number, ms?: number | null) => {
    const value = formatSpeed(tokens ?? 0, ms);
    return value ? `${value} tokens per second` : "Not measured yet";
  };
  return (
    <>
      <div>
        <div className="field-row">
          <strong>Context used</strong>
          <span className="grow" />
          <span className="muted">
            {use.used.toLocaleString()} of {use.limit.toLocaleString()} tokens
          </span>
        </div>
        <div className="progress-track" role="img" aria-label={`${use.percent}% used`}>
          <div className="progress-fill" style={{ width: `${use.percent}%` }} />
        </div>
        <p className="hint">
          Everything the model reads again for each answer. A smaller context answers faster.
          {longFrom < own &&
            ` Here the model sets the limit: a quarter of the ${modelContext.toLocaleString()} tokens it can hold stays free for the answer.`}
        </p>
      </div>
      <dl className="facts">
        <Fact label="Your limit for a chat">
          {longFrom < own
            ? `${longFrom.toLocaleString("en-US")}, because the model holds ${modelContext.toLocaleString("en-US")} tokens`
            : `${own.toLocaleString("en-US")} tokens`}
          {onChatLimit && (
            <button type="button" className="text-link" aria-label="Change your limit for a chat" onClick={onChatLimit}>
              Change
            </button>
          )}
        </Fact>
        <Fact label="Model can hold">
          {modelContext ? `${modelContext.toLocaleString()} tokens` : "Not reported"}
          {onModelContext && (
            <button
              type="button"
              className="text-link"
              aria-label="Change what the model can hold"
              onClick={onModelContext}
            >
              Change
            </button>
          )}
        </Fact>
        {!away && <Fact label="Reading">{speed(timing?.read_tokens, timing?.read_ms)}</Fact>}
        <Fact label="Writing">{speed(timing?.written_tokens, timing?.write_ms)}</Fact>
        <Fact label="First word after">
          {timing?.first_token_ms != null ? formatDuration(timing.first_token_ms) : "Not measured yet"}
        </Fact>
        {!away && <Fact label="Earlier messages">{CACHE_WORDS[t?.kv_cache_status ?? "Cold"]}</Fact>}
        {h.mode === "code" && (
          <Fact label="From the project">
            {h.notes
              ? `${h.notes.file}, about ${h.notes.tokens} tokens`
              : h.projectPrompts?.notes_file
                ? `${h.projectPrompts.notes_file} is switched off`
                : "No AGENTS.md or CLAUDE.md"}
          </Fact>
        )}
      </dl>
      {h.spending && (away || costWords(h.spending.chat)) && <Costs use={h.spending} model={h.model} />}
      <UsageExport h={h} />
      <Field label="When a chat gets long">
        <select
          className="input-line ui-select"
          value={shortening}
          disabled={!session}
          aria-describedby="about-shortening"
          onChange={(e) => void h.updateSession(shorteningSettings(e.target.value as Shortening))}
        >
          {SHORTENING_CHOICES.map(([value, words]) => (
            <option key={value} value={value}>{words}</option>
          ))}
        </select>
      </Field>
      <p className={shortening === "smart_compress" ? "hint warn-text" : "hint"} id="about-shortening">
        {shorteningHint(shortening, away)}
      </p>
      {SHORTEN_ACTIONS.map(([kind, title, description]) =>
        kind === "checkpoint" && h.mode !== "code" ? null : (
          <div key={kind}>
            <button
              type="button"
              className="btn"
              disabled={!session || busy}
              aria-describedby={`about-${kind}`}
              title={`/${kind}`}
              onClick={() => void h.archive(kind)}
            >
              {title}
            </button>
            <p className="hint" id={`about-${kind}`}>{description}</p>
          </div>
        ),
      )}
      <p className="hint">
        Use <code>/compress all</code> to archive the entire chat with a model summary.
        Archived messages stay searchable on your disk.
      </p>
    </>
  );
}

const SHOWN_AT_ONCE = 20;

/** Few changed lines are shown right away, many wait for a click. */
function ChangedLines({ diff }: { diff?: string }) {
  const [asked, setAsked] = useState<boolean | null>(null);
  if (!diff) return null;
  const { added, removed, rows } = readDiff(diff);
  const open = asked ?? rows.length <= SHOWN_AT_ONCE;
  return (
    <>
      {rows.length > SHOWN_AT_ONCE && (
        <button type="button" className="ghost-btn" aria-expanded={open} onClick={() => setAsked(!open)}>
          {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
          {open ? "Hide" : "Show"} the changes (+{added} -{removed})
        </button>
      )}
      {open && <DiffView diff={diff} />}
    </>
  );
}

function ChangesTab({ h, onOpenFile }: { h: Harness; onOpenFile?: (path: string) => void }) {
  const [view, setView] = useState<"file" | "timeline">("file");
  if (h.snapshots.length === 0) {
    return <p className="hint">Files the model edits in this session appear here, with an Undo button.</p>;
  }
  const project = h.activeSession?.workspace_root ?? "";
  // The changed lines are with the answers that made the edits, the one in progress included
  const answers = h.timeline.filter((e) => e.kind === "assistant");
  const diffs = new Map<number, string>();
  const stats = new Map<number, { added: number; removed: number; editCount?: number }>();
  for (const part of [...answers, ...(h.live ? [h.live.answer] : [])].flatMap((a) => a.parts)) {
    for (const item of part.kind === "tools" ? part.items : []) {
      const info = editOf(item);
      if (info.step !== undefined) {
        if (info.diff) diffs.set(info.step, info.diff);
        stats.set(info.step, { added: info.added, removed: info.removed, editCount: info.editCount });
      }
    }
  }
  const relPath = (abs: string) => {
    const prefix = project.replace(/[\\/]+$/, "");
    if (prefix && abs.startsWith(prefix)) return abs.slice(prefix.length).replace(/^[\\/]+/, "");
    return abs;
  };
  const sorted = [...h.snapshots].sort((a, b) => b.step_id - a.step_id);
  const byFile = new Map<
    string,
    { path: string; rel: string; steps: typeof sorted; added: number; removed: number; createdNew: boolean }
  >();
  let totalAdded = 0;
  let totalRemoved = 0;
  for (const snap of sorted) {
    const st = stats.get(snap.step_id);
    const add = st?.added ?? 0;
    const rem = st?.removed ?? 0;
    totalAdded += add;
    totalRemoved += rem;
    const existing = byFile.get(snap.target_path);
    if (existing) {
      existing.steps.push(snap);
      existing.added += add;
      existing.removed += rem;
      existing.createdNew ||= snap.created_new;
    } else {
      byFile.set(snap.target_path, {
        path: snap.target_path,
        rel: relPath(snap.target_path),
        steps: [snap],
        added: add,
        removed: rem,
        createdNew: snap.created_new,
      });
    }
  }
  const fileCount = byFile.size;
  return (
    <>
      <div className="changes-summary">
        <span className="changes-summary-text">
          <strong>{fileCount === 1 ? "1 file changed" : `${fileCount} files changed`}</strong>
          {(totalAdded > 0 || totalRemoved > 0) && (
            <span className="delta-chips">
              {totalAdded > 0 && <span className="delta-add">+{totalAdded}</span>}
              {totalRemoved > 0 && <span className="delta-del">−{totalRemoved}</span>}
            </span>
          )}
        </span>
        <div className="view-toggle" role="group" aria-label="Changes view">
          <button type="button" className="btn small plain" aria-pressed={view === "file"} onClick={() => setView("file")}>
            By file
          </button>
          <button type="button" className="btn small plain" aria-pressed={view === "timeline"} onClick={() => setView("timeline")}>
            Timeline
          </button>
        </div>
      </div>
      <SmallMistakes key={h.activeSession?.id} h={h} onOpenFile={onOpenFile} />
      {view === "file" ? (
        <ul className="plain-list">
          {[...byFile.values()].map((group) => {
            const latest = group.steps[0];
            return (
              <li key={group.path} className="change">
                <div className="list-row">
                  <FilePen size={14} />
                  <span className="list-row-text" title={group.path}>
                    {group.rel}
                  </span>
                  {group.createdNew && <span className="tag">new</span>}
                  {group.steps.length > 1 && <span className="tag">{group.steps.length}×</span>}
                  {(group.added > 0 || group.removed > 0) && (
                    <span className="delta-chips">
                      {group.added > 0 && <span className="delta-add">+{group.added}</span>}
                      {group.removed > 0 && <span className="delta-del">−{group.removed}</span>}
                    </span>
                  )}
                  {onOpenFile && (
                    <button
                      type="button"
                      className="ghost-btn"
                      aria-label={`Open ${group.rel}`}
                      title="Open file in the editor"
                      onClick={() => onOpenFile(group.rel)}
                    >
                      <ExternalLink size={13} />
                    </button>
                  )}
                  <button
                    type="button"
                    className="ghost-btn"
                    title="Put this file back to how it was before the latest edit"
                    onClick={() => void h.undoEdit(latest.step_id)}
                  >
                    <RotateCcw size={13} />
                    Undo
                  </button>
                </div>
                <ChangedLines diff={diffs.get(latest.step_id)} />
              </li>
            );
          })}
        </ul>
      ) : (
        <ul className="plain-list">
          {sorted.map((snap) => {
            const rel = relPath(snap.target_path);
            const st = stats.get(snap.step_id);
            return (
              <li key={snap.step_id} className="change">
                <div className="list-row">
                  <FilePen size={14} />
                  <span className="list-row-text" title={snap.target_path}>
                    {rel}
                  </span>
                  {snap.created_new && <span className="tag">new</span>}
                  {st?.editCount && st.editCount > 1 && <span className="tag">{st.editCount} edits</span>}
                  {onOpenFile && (
                    <button
                      type="button"
                      className="ghost-btn"
                      aria-label={`Open ${rel}`}
                      title="Open file in the editor"
                      onClick={() => onOpenFile(rel)}
                    >
                      <ExternalLink size={13} />
                    </button>
                  )}
                  <button
                    type="button"
                    className="ghost-btn"
                    title="Put this file back to how it was before the edit"
                    onClick={() => void h.undoEdit(snap.step_id)}
                  >
                    <RotateCcw size={13} />
                    Undo
                  </button>
                </div>
                <ChangedLines diff={diffs.get(snap.step_id)} />
              </li>
            );
          })}
        </ul>
      )}
    </>
  );
}

type ArchivedPart = NonNullable<Harness["archives"]>["chunks"][number];

const HEADLINES = 8;

/** How each message of an archived part begins. Parts from earlier versions only know the first one. */
function Headlines({ part }: { part: ArchivedPart }) {
  const known = part.metadata?.topics;
  const all = Array.isArray(known) && known.length > 0 ? known.map(String) : [part.summary || part.chunk_name];
  const count = part.turn_end - part.turn_start + 1;
  return (
    <>
      <span className="list-row-text headlines">
        {all.slice(0, HEADLINES).map((headline, index) => (
          <span key={index}>{headline}</span>
        ))}
        {all.length > HEADLINES && <span className="muted">and {all.length - HEADLINES} more</span>}
      </span>
      <span className="muted">{count === 1 ? "1 message" : `${count} messages`}</span>
    </>
  );
}

function ArchiveTab({ h }: { h: Harness }) {
  const [open, setOpen] = useState<(TextSliceResponse & { isMessages?: boolean }) | null>(null);
  const [error, setError] = useState("");
  const sessionId = h.activeSession?.id;

  const show = (read: Promise<TextSliceResponse> | undefined, isMessages = false) => {
    setError("");
    read
      ?.then((text) => setOpen({ ...text, isMessages }))
      .catch((err) => setError(err instanceof Error ? err.message : String(err)));
  };
  const chunks = h.archives?.chunks ?? [];
  const files = h.scratch?.files ?? [];
  const summary = h.archives?.compressed_summary ?? "";
  const summaryMode = h.archives?.compressed_summary_mode ?? "";
  const busy = h.live !== null;
  if (open) {
    return (
      <>
        <button type="button" className="btn plain" onClick={() => setOpen(null)}>
          Back
        </button>
        {open.isMessages ? (
          <div className="text-box">
            <Markdown text={readableMessages(open.content)} />
          </div>
        ) : (
          <pre className="text-box">{open.content}</pre>
        )}
        {open.end_line < open.total_lines && (
          <p className="hint">
            The first {open.end_line.toLocaleString()} of {open.total_lines.toLocaleString()} lines.
          </p>
        )}
      </>
    );
  }
  return (
    <>
      {error && <p className="error-text">{error}</p>}
      {summary && (
        <>
          <div className="field-row wrap" style={{ alignItems: "center", justifyContent: "space-between" }}>
            <h3 className="list-label" style={{ margin: 0 }}>
              Compressed summary{" "}
              <span className="muted">({summaryMode === "llm" ? "Smart · LLM" : "Fast · 0 LLM"})</span>
            </h3>
            <button
              type="button"
              className="ghost-btn"
              disabled={!sessionId || busy}
              title="Remove the compressed summary from active context (archived disk files stay untouched)"
              onClick={() => void h.clearCompressedSummary()}
            >
              Clear summary
            </button>
          </div>
          <div className="text-box">
            <Markdown text={summary} />
          </div>
        </>
      )}
      <h3 className="list-label">Older messages</h3>
      {chunks.length === 0 && <p className="hint">Nothing archived yet.</p>}
      <ul className="plain-list">
        {chunks.map((chunk) => (
          <li key={chunk.chunk_name}>
            <button
              type="button"
              className="list-row"
              onClick={() => sessionId && show(h.client?.readArchiveSlice(sessionId, chunk.chunk_name), true)}
            >
              <Headlines part={chunk} />
            </button>
          </li>
        ))}
      </ul>
      {files.length > 0 && (
        <>
          <h3 className="list-label">Long tool results</h3>
          <ul className="plain-list">
            {files.map((file) => (
              <li key={file.name}>
                <button
                  type="button"
                  className="list-row"
                  onClick={() => sessionId && show(h.client?.readScratchSlice(sessionId, file.name))}
                >
                  <span className="list-row-text">{file.name}</span>
                  <span className="muted">{file.line_count} lines</span>
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}

const STEPS_AT_FIRST = 20;

/** Times are saved for the model, in UTC. A person reads the time of their own clock. */
const ownTimes = (text: string) =>
  text.replace(/\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:\+00:00|Z)/g, (time) =>
    new Date(time).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }),
  );

function NotesTab({ h }: { h: Harness }) {
  const [all, setAll] = useState(false);
  const worklog = h.worklog?.worklog.trim() ?? "";
  // The last step is the one somebody looks for, and a long session has hundreds
  const steps = worklog.split(/^(?=### Step \d)/m).slice(1).reverse();
  const shown = steps.length === 0 ? worklog : (all ? steps : steps.slice(0, STEPS_AT_FIRST)).join("\n");
  return (
    <>
      <p className="hint">
        The app keeps these notes by itself, so another model can take over without reading everything.
      </p>
      <h3 className="list-label">For the next model</h3>
      <div className="text-box">
        {h.worklog?.handoff.trim() ? <Markdown text={ownTimes(h.worklog.handoff)} /> : "Nothing yet."}
      </div>
      <h3 className="list-label">What was done{steps.length > 1 ? ", the last step first" : ""}</h3>
      <div className="text-box">{shown ? <Markdown text={ownTimes(shown)} /> : "Nothing yet."}</div>
      {!all && steps.length > STEPS_AT_FIRST && (
        <button type="button" className="btn plain" onClick={() => setAll(true)}>
          Show all {steps.length} steps
        </button>
      )}
    </>
  );
}

function MapTab({ h, onOpenFile }: { h: Harness; onOpenFile?: (path: string) => void }) {
  const [busy, setBusy] = useState(false);
  const nodes = h.graph?.build.nodes_count ?? 0;
  const view = h.graph?.view;
  return (
    <>
      <div className="field-row">
        <span className="muted">
          {nodes > 0 ? `${nodes.toLocaleString()} parts of the code found` : (h.graph?.build.message ?? "No map yet.")}
        </span>
        <span className="grow" />
        <button
          type="button"
          className="btn"
          disabled={busy || !h.activeSession}
          onClick={() => {
            setBusy(true);
            void h.refreshInspector("map", true).finally(() => setBusy(false));
          }}
        >
          <RefreshCw size={13} />
          {busy ? "Building" : "Rebuild"}
        </button>
      </div>
      {h.graph?.overview && (
        <>
          {view && <ProjectMap view={view} onOpenFile={onOpenFile} />}
          <details className="map-raw">
            <summary>What the model reads about it</summary>
            <div className="text-box">
              <Markdown text={h.graph.overview} />
            </div>
          </details>
        </>
      )}
    </>
  );
}

/** Extra facts and tools for the open conversation: a bar at the right edge, and beside it the one that is open. */
export function DetailsPanel({
  h,
  tab,
  onSelectTab,
  onClose,
  onPreviewUrl,
  onOpenFile,
  onChatLimit,
  onModelContext,
}: {
  h: Harness;
  /** Nothing is open: only the bar is shown */
  tab: InspectorTab | null;
  onSelectTab: (tab: InspectorTab) => void;
  onClose: () => void;
  onPreviewUrl?: (url: string, title: string) => void;
  onOpenFile?: (path: string) => void;
} & LimitActions) {
  const tabs = TABS.filter(([, , modes]) => modes.includes(h.mode === "code" ? "code" : "chat"));
  const shown = tab === null ? null : tabs.some(([id]) => id === tab) ? tab : "context";
  const sessionId = h.activeSession?.id;
  const { refreshInspector } = h;
  useEffect(() => {
    if (sessionId && shown) void refreshInspector(shown);
  }, [shown, sessionId, refreshInspector]);

  const body = shown && {
    tasks: (
      <>
        <JobPanel key={sessionId ?? "new"} h={h} />
        <Requirements key={`req-${sessionId ?? "new"}`} h={h} />
        <AgentsPanel key={`agents-${sessionId ?? "new"}`} h={h} />
      </>
    ),
    context: <ContextTab h={h} onChatLimit={onChatLimit} onModelContext={onModelContext} />,
    changes: <ChangesTab h={h} onOpenFile={onOpenFile} />,
    git: <GitTab key={sessionId ?? h.project} h={h} />,
    servers: <ServersTab key={sessionId ?? "srv"} h={h} onPreviewUrl={onPreviewUrl} />,
    browser: <BrowserTab key={sessionId ?? "browser"} h={h} />,
    archive: <ArchiveTab key={sessionId ?? "new"} h={h} />,
    notes: <NotesTab h={h} />,
    map: <MapTab h={h} onOpenFile={onOpenFile} />,
    terminal: <Terminal key={sessionId ?? "new"} output={h.terminal} onRun={h.runInTerminal} />,
  }[shown];

  return (
    <aside className={`details ${shown ? "open" : ""}`} aria-label="Details">
      {shown && (
        <div className="details-panel">
          <div className="details-head">
            <h2>{tabs.find(([id]) => id === shown)?.[1]}</h2>
            <button type="button" className="ghost-btn" aria-label="Close details" title="Close" onClick={onClose}>
              <X size={16} />
            </button>
          </div>
          <div className="details-body" role="tabpanel">
            <ErrorBoundary key={shown} title="This panel">
              {body}
            </ErrorBoundary>
          </div>
        </div>
      )}
      <div
        className="tool-rail"
        role="tablist"
        aria-label="Details"
        aria-orientation="vertical"
        onKeyDown={(e) => {
          const step = { ArrowUp: -1, ArrowLeft: -1, ArrowDown: 1, ArrowRight: 1 }[e.key];
          if (!step) return;
          e.preventDefault();
          const buttons = [...e.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]')];
          const next = (buttons.indexOf(document.activeElement as HTMLButtonElement) + step + tabs.length) % tabs.length;
          onSelectTab(tabs[next][0]);
          buttons[next]?.focus();
        }}
      >
        {tabs.map(([id, label, , Icon]) => (
          <button
            key={id}
            type="button"
            role="tab"
            className={`tool-item ${id === "context" && tabs.length > 2 ? "apart" : ""}`}
            aria-selected={shown === id}
            // One more click on the open one closes it
            onClick={() => (shown === id ? onClose() : onSelectTab(id))}
          >
            <Icon size={18} strokeWidth={1.8} />
            {label}
          </button>
        ))}
      </div>
    </aside>
  );
}
