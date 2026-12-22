import { memo, useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import {
  AlertTriangle,
  Archive,
  Command,
  Download,
  Folder,
  Layers,
  PanelRightClose,
  PanelRightOpen,
  Sparkles,
} from "lucide-react";
import {
  type ApprovalScope,
  type ArchivesResponse,
  type GraphViewResponse,
  HarnassClient,
  type LoadedModelInfo,
  type PreflightReport,
  type ProjectPromptsResponse,
  type ProviderType,
  type ReasoningMode,
  resolveBackendConnection,
  type RolloverMode,
  type RuntimeSettingsResponse,
  type ScratchListResponse,
  type SessionInfo,
  type SkillDocument,
  type SnapshotEntry,
  type SseEvent,
  type StoredMessage,
  type StoredPermissionRule,
  type TelemetryEventData,
  type TerminalMode,
  type ToolCallEventData,
  type ToolResultEventData,
  type UpdateSettingsRequest,
  type WorklogResponse,
  pickWorkspaceViaDesktopDialog,
} from "./api/client";
import {
  findMatchingModel,
  getModelCapabilities,
  pickPreferredModel,
  resolveEffectiveReasoningLevel,
} from "./utils/modelMeta";
import { normalizeWorkspacePath, sameWorkspace, workspaceDisplayName } from "./utils/workspace";
import { Composer } from "./components/Composer";
import { ContextDrawer, type DrawerTab } from "./components/ContextDrawer";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { MarkdownCanvas } from "./components/MarkdownCanvas";
import {
  CommandPaletteModal,
  type PaletteAction,
  type SettingsSection,
  SettingsModal,
  SkillsModal,
} from "./components/Modals";
import { type LiveStatus, Sidebar } from "./components/Sidebar";
import {
  PermissionBar,
  ThoughtAccordion,
  type TimelineToolItem,
  ToolEventRow,
  TurnActivityBar,
  type TurnActivityStage,
} from "./components/ToolEventRow";
import {
  type ChatFsmEvent,
  type ChatFsmState,
  chatFsmReducer,
  initialChatFsmState,
  isTurnActive,
  type PermissionPrompt,
} from "./state/chatFsm";
import { isNearScrollBottom } from "./utils/streamBlocks";

type TimelineEntry =
  | {
      kind: "user";
      id: string;
      text: string;
      archived?: boolean;
    }
  | {
      kind: "assistant";
      id: string;
      modelId?: string;
      thinking: string;
      thinkingTokens?: number;
      durationSec?: number;
      content: string;
      toolItems: TimelineToolItem[];
      notices: string[];
      error?: string;
      cutOff?: boolean;
      archived?: boolean;
    }
  | {
      kind: "divider";
      id: string;
      text: string;
    };

interface StreamingTurnState {
  id: string;
  modelId?: string;
  thinking: string;
  thinkingTokens?: number;
  reportedThinkingTokens?: number;
  content: string;
  toolItems: TimelineToolItem[];
  notices: string[];
  startedAtMs: number;
  thinkingStartedAtMs?: number;
  durationSec?: number;
  needsThinkBreak?: boolean;
  needsContentBreak?: boolean;
  statusStage: TurnActivityStage;
  statusLabel: string;
  statusStep?: number;
  statusKvStatus?: string;
  statusPromptTokens?: number;
}

/** An answer in progress. Kept per chat, so it carries on while another chat is open. */
interface LiveTurn {
  controller: AbortController;
  /** The chat up to and including the message being answered */
  timeline: TimelineEntry[];
  draft: StreamingTurnState;
  fsm: ChatFsmState;
  permissionPrompt: PermissionPrompt | null;
}

function buildDefaultTelemetry(
  sess: SessionInfo,
  softCap: number,
  modelMeta: LoadedModelInfo | null,
): TelemetryEventData {
  return {
    provider: sess.provider,
    active_model_id: sess.active_model_id,
    dialect: modelMeta?.dialect ?? "generic_openai",
    ttft_ms: null,
    prefill_tok_s: null,
    gen_tok_s: null,
    prompt_tokens: sess.last_prompt_tokens || 0,
    completion_tokens: 0,
    hot_tokens_estimate: sess.last_prompt_tokens || 0,
    soft_token_cap: softCap,
    engine_context_length: modelMeta?.context_length ?? null,
    kv_cache_status: sess.last_prefix_hash ? "Warm" : "Cold",
  };
}

function buildTimelineFromMessages(messages: StoredMessage[]): TimelineEntry[] {
  const entries: TimelineEntry[] = [];
  const callIndexMap = new Map<string, { entryIdx: number; toolIdx: number }>();
  let seenArchived = false;
  let insertedRolloverSeam = false;
  let lastModelId = "";

  for (const row of messages) {
    const msg = row.message;
    if (row.is_archived) {
      seenArchived = true;
    } else if (seenArchived && !insertedRolloverSeam) {
      insertedRolloverSeam = true;
      entries.push({
        kind: "divider",
        id: `seam_${row.id}`,
        text: "Older messages were moved to the archive. The model can still look them up.",
      });
    }

    if (msg.role === "system") {
      if (msg.content.includes("CHECKPOINT") || msg.content.includes("HANDOFF")) {
        entries.push({
          kind: "divider",
          id: `sys_${row.id}`,
          text: msg.content.slice(0, 140),
        });
      }
      continue;
    }

    if (msg.role === "user") {
      entries.push({
        kind: "user",
        id: `m_${row.id}`,
        text: msg.content,
        archived: row.is_archived,
      });
      continue;
    }

    if (msg.role === "assistant") {
      if (msg.model_id && lastModelId && msg.model_id !== lastModelId) {
        entries.push({
          kind: "divider",
          id: `handoff_${row.id}`,
          text: `Model handoff: ${lastModelId} -> ${msg.model_id}`,
        });
      }
      if (msg.model_id) {
        lastModelId = msg.model_id;
      }

      const toolItems: TimelineToolItem[] = (msg.tool_calls || []).map((tc) => ({
        call: {
          id: tc.id,
          name: tc.name,
          arguments: tc.arguments || {},
        },
      }));

      const entryIdx = entries.length;
      toolItems.forEach((item, toolIdx) => {
        if (item.call.id) {
          callIndexMap.set(item.call.id, { entryIdx, toolIdx });
        }
      });

      const notices: string[] = [];
      if (msg.skill_note) {
        notices.push(`Skill note: ${msg.skill_note}`);
      }
      let content = msg.content || "";
      let errorText: string | undefined;
      if (msg.name === "stream_error") {
        const match = content.match(/(?:^|\n\n)\[Stream error:\s*([\s\S]+?)\]$/);
        if (match) {
          errorText = match[1].trim();
          content = content.slice(0, match.index).trim();
        } else if (content.trim()) {
          errorText = content.trim();
          content = "";
        }
      } else if (msg.name === "stream_aborted") {
        notices.push("Aborted by user");
        if (content.trim() === "[Aborted by user]") {
          content = "";
        }
      }

      entries.push({
        kind: "assistant",
        id: `m_${row.id}`,
        modelId: msg.model_id || undefined,
        thinking: msg.thinking || "",
        thinkingTokens: msg.thinking_tokens ?? undefined,
        content,
        toolItems,
        notices,
        error: errorText,
        cutOff: msg.name === "cut_off",
        archived: row.is_archived,
      });
      continue;
    }

    if (msg.role === "tool") {
      const target = msg.tool_call_id ? callIndexMap.get(msg.tool_call_id) : undefined;
      if (target) {
        const entry = entries[target.entryIdx];
        if (entry && entry.kind === "assistant") {
          const rawOut = msg.content || "";
          const isErr = rawOut.startsWith("ERROR:") || rawOut.startsWith("Tool error");
          const result: ToolResultEventData = {
            tool_call_id: msg.tool_call_id || entry.toolItems[target.toolIdx].call.id,
            tool_name: msg.name || entry.toolItems[target.toolIdx].call.name,
            ok: !isErr,
            output: isErr ? "" : rawOut,
            error: isErr ? rawOut : null,
          };
          entry.toolItems[target.toolIdx] = {
            ...entry.toolItems[target.toolIdx],
            result,
          };
        }
      }
    }
  }

  return entries;
}

const HistoryEntryRow = memo(function HistoryEntryRow({
  entry,
  snapshotsByStep,
  onRestoreSnapshot,
  onContinue,
}: {
  entry: TimelineEntry;
  snapshotsByStep: Map<number, SnapshotEntry>;
  onRestoreSnapshot: (stepId: number) => void;
  onContinue?: () => void;
}) {
  if (entry.kind === "divider") {
    return <div className="divider-pill">{entry.text}</div>;
  }

  if (entry.kind === "user") {
    return (
      <div className="turn-block" style={entry.archived ? { opacity: 0.72 } : undefined}>
        <div className="user-bubble">{entry.text}</div>
      </div>
    );
  }

  return (
    <div className="turn-block" style={entry.archived ? { opacity: 0.78 } : undefined}>
      {entry.notices.map((note, idx) => (
        <div key={idx} className="pill" style={{ alignSelf: "flex-start" }}>
          <Sparkles size={11} />
          <span>{note}</span>
        </div>
      ))}
      {entry.thinking && (
        <ThoughtAccordion
          thinking={entry.thinking}
          durationSec={entry.durationSec}
          thinkingTokens={entry.thinkingTokens}
        />
      )}
      {entry.toolItems.map((item, idx) => {
        const match = item.result?.output?.match(/snapshot=step_(\d+)/);
        const snap = match ? snapshotsByStep.get(Number(match[1])) : undefined;
        return (
          <ToolEventRow
            key={item.call.id || `${entry.id}_t_${idx}`}
            item={item}
            matchingSnapshot={snap}
            onRestoreSnapshot={onRestoreSnapshot}
          />
        );
      })}
      {entry.content && <MarkdownCanvas content={entry.content} />}
      {entry.error && (
        <div className="stream-error-card" role="alert">
          <AlertTriangle size={15} className="stream-error-icon" />
          <div className="stream-error-text mono">{entry.error}</div>
        </div>
      )}
      {entry.cutOff && (
        <div className="cut-off-row">
          <span>This answer reached the length limit.</span>
          {onContinue && (
            <button type="button" className="icon-btn" onClick={onContinue}>
              Continue
            </button>
          )}
        </div>
      )}
    </div>
  );
});

export function App() {
  const [client, setClient] = useState<HarnassClient | null>(null);
  const [bootError, setBootError] = useState<string | null>(null);

  const [theme, setTheme] = useState<"light" | "dark">(() => {
    const saved = window.localStorage.getItem("harnass_theme");
    return saved === "dark" ? "dark" : "light";
  });

  const [workspaceRoot, setWorkspaceRoot] = useState<string>(() => {
    return window.localStorage.getItem("harnass_workspace") || ".";
  });
  const [workspaces, setWorkspaces] = useState<string[]>([]);
  const [provider, setProvider] = useState<ProviderType>("lmstudio");
  const [models, setModels] = useState<LoadedModelInfo[]>([]);
  const [modelsError, setModelsError] = useState<string | null>(null);
  const [loadingModelId, setLoadingModelId] = useState<string | null>(null);
  const [activeModelId, setActiveModelId] = useState<string>("");
  const [draftReasoningLevel, setDraftReasoningLevel] = useState<string>("");
  const [draftPreserveThinking, setDraftPreserveThinking] = useState<boolean>(false);
  const [draftChatOnly, setDraftChatOnly] = useState<boolean>(false);
  const [draftWebEnabled, setDraftWebEnabled] = useState<boolean>(false);
  const [draftTerminalMode, setDraftTerminalMode] = useState<TerminalMode>("advanced");
  const [externalDraft, setExternalDraft] = useState<{ id: number; text: string } | null>(null);

  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [activeSession, setActiveSession] = useState<SessionInfo | null>(null);

  const [timeline, setTimelineState] = useState<TimelineEntry[]>([]);
  // Mirrors the state so sending a message can read it without waiting for a render
  const timelineRef = useRef<TimelineEntry[]>([]);
  const setTimeline = useCallback(
    (next: TimelineEntry[] | ((prev: TimelineEntry[]) => TimelineEntry[])) => {
      timelineRef.current = typeof next === "function" ? next(timelineRef.current) : next;
      setTimelineState(timelineRef.current);
    },
    [],
  );
  const [streamingTurn, setStreamingTurn] = useState<StreamingTurnState | null>(null);
  const [fsm, dispatchFsm] = useReducer(chatFsmReducer, initialChatFsmState);
  const [permissionPrompt, setPermissionPrompt] = useState<PermissionPrompt | null>(null);
  const [bannerError, setBannerError] = useState<string | null>(null);

  // Everything above shows one chat. Answers belong to the chat they were asked in, so
  // stream events only touch that state while their chat is the one on screen.
  const liveTurnsRef = useRef(new Map<string, LiveTurn>());
  const viewedSessionIdRef = useRef<string | null>(null);
  const sessionLoadRef = useRef<Promise<void> | null>(null);
  const [liveStatus, setLiveStatus] = useState<Record<string, LiveStatus>>({});

  /** Wrap a setter so a late response for a chat that is no longer open is dropped. */
  const ifViewed = useCallback(
    <T,>(sessionId: string, apply: (value: T) => void) =>
      (value: T) => {
        if (viewedSessionIdRef.current === sessionId) apply(value);
      },
    [],
  );

  const markLive = useCallback((sessionId: string, status: LiveStatus | null) => {
    setLiveStatus(({ [sessionId]: _old, ...others }) =>
      status ? { ...others, [sessionId]: status } : others,
    );
  }, []);

  const [telemetry, setTelemetry] = useState<TelemetryEventData | null>(null);
  const [snapshots, setSnapshots] = useState<SnapshotEntry[]>([]);
  const [skills, setSkills] = useState<SkillDocument[]>([]);
  const [settings, setSettings] = useState<RuntimeSettingsResponse | null>(null);
  const [projectPrompts, setProjectPrompts] = useState<ProjectPromptsResponse | null>(null);
  const [rules, setRules] = useState<StoredPermissionRule[]>([]);
  const [preflight, setPreflight] = useState<PreflightReport | null>(null);

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [drawerTab, setDrawerTab] = useState<DrawerTab>("tokens");
  const [worklogData, setWorklogData] = useState<WorklogResponse | null>(null);
  const [graphData, setGraphData] = useState<GraphViewResponse | null>(null);
  const [archivesData, setArchivesData] = useState<ArchivesResponse | null>(null);
  const [scratchData, setScratchData] = useState<ScratchListResponse | null>(null);
  const [terminalHistory, setTerminalHistory] = useState<string[]>([]);

  const [paletteOpen, setPaletteOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsSection, setSettingsSection] = useState<SettingsSection | null>(null);
  const [skillsOpen, setSkillsOpen] = useState(false);

  const openSettingsAt = useCallback((sec: SettingsSection | null = null) => {
    setSettingsSection(sec);
    setSettingsOpen(true);
  }, []);

  const resetActiveChatView = useCallback(() => {
    viewedSessionIdRef.current = null;
    setActiveSession(null);
    userPickedModelRef.current = false;
    setPreflight(null);
    setTimeline([]);
    setSnapshots([]);
    setArchivesData(null);
    setScratchData(null);
    setWorklogData(null);
    setGraphData(null);
    setTelemetry(null);
    setStreamingTurn(null);
    setPermissionPrompt(null);
    setBannerError(null);
    dispatchFsm({ type: "RESET" });
  }, []);

  const chatScrollRef = useRef<HTMLDivElement | null>(null);
  const stickyScrollRef = useRef(true);
  const activeModelIdRef = useRef(activeModelId);
  activeModelIdRef.current = activeModelId;
  const activeSessionRef = useRef(activeSession);
  activeSessionRef.current = activeSession;
  const providerRef = useRef(provider);
  providerRef.current = provider;
  const settingsRef = useRef(settings);
  settingsRef.current = settings;
  const modelsRef = useRef(models);
  modelsRef.current = models;
  const userPickedModelRef = useRef(false);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    window.localStorage.setItem("harnass_theme", theme);
  }, [theme]);

  const snapshotsByStep = useMemo(() => {
    const map = new Map<number, SnapshotEntry>();
    for (const s of snapshots) {
      map.set(s.step_id, s);
    }
    return map;
  }, [snapshots]);

  const activeModelMeta = useMemo(
    () => findMatchingModel(models, activeModelId),
    [models, activeModelId],
  );

  const scrollToBottomIfSticky = useCallback(() => {
    const el = chatScrollRef.current;
    if (!el || !stickyScrollRef.current) return;
    el.scrollTop = el.scrollHeight;
  }, []);

  useEffect(() => {
    scrollToBottomIfSticky();
  }, [
    timeline,
    streamingTurn?.content,
    streamingTurn?.thinking,
    streamingTurn?.toolItems.length,
    streamingTurn?.statusLabel,
    permissionPrompt,
    scrollToBottomIfSticky,
  ]);

  const refreshModels = useCallback(
    async (
      c: HarnassClient,
      targetProvider: ProviderType,
      opts?: { preferredModelId?: string; syncSessionPlaceholder?: boolean },
    ): Promise<LoadedModelInfo[]> => {
      try {
        const list = await c.listModels(targetProvider);
        modelsRef.current = list;
        setModelsError(null);
        setModels(list);
        const loadedFirst = pickPreferredModel(list);
        const curSess = activeSessionRef.current;
        const candidateId =
          opts?.preferredModelId ??
          (activeModelIdRef.current || curSess?.active_model_id || "");
        const matched = candidateId ? findMatchingModel(list, candidateId) : null;
        const hasExplicitSavedModel = Boolean(
          curSess?.active_model_id &&
            curSess.active_model_id !== "local-model" &&
            candidateId === curSess.active_model_id,
        );

        let resolvedId = candidateId;
        if (
          matched &&
          !matched.is_loaded &&
          loadedFirst?.is_loaded &&
          ((!userPickedModelRef.current && !hasExplicitSavedModel) || candidateId === "local-model")
        ) {
          resolvedId = loadedFirst.model_id;
        } else if (matched) {
          resolvedId = matched.model_id;
        } else if (loadedFirst) {
          resolvedId = loadedFirst.model_id;
        }

        if (resolvedId && resolvedId !== activeModelIdRef.current) {
          setActiveModelId(resolvedId);
        }

        if (
          opts?.syncSessionPlaceholder &&
          curSess &&
          curSess.provider === targetProvider &&
          loadedFirst?.is_loaded &&
          (curSess.active_model_id === "local-model" || !curSess.active_model_id)
        ) {
          void c
            .updateSession(curSess.id, { active_model_id: loadedFirst.model_id })
            .then((updated) => {
              setActiveSession((prev) => (prev?.id === updated.id ? updated : prev));
              setSessions((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
            })
            .catch(() => {});
        }
        return list;
      } catch (err) {
        setModels([]);
        setModelsError(err instanceof Error ? err.message : String(err));
        return [];
      }
    },
    [],
  );

  const loadSessionDetails = useCallback(
    async (c: HarnassClient, sess: SessionInfo) => {
      const live = liveTurnsRef.current.get(sess.id);
      viewedSessionIdRef.current = sess.id;
      setActiveSession(sess);
      setWorkspaceRoot(sess.workspace_root);
      window.localStorage.setItem("harnass_workspace", sess.workspace_root);
      const providerChanged = sess.provider !== providerRef.current;
      setProvider(sess.provider);
      const effectiveSessModel =
        sess.active_model_id && sess.active_model_id !== "local-model"
          ? sess.active_model_id
          : activeModelIdRef.current || pickPreferredModel(modelsRef.current)?.model_id || "local-model";
      if (effectiveSessModel) {
        setActiveModelId(effectiveSessModel);
      }
      userPickedModelRef.current = Boolean(
        sess.active_model_id && sess.active_model_id !== "local-model",
      );
      setDraftReasoningLevel(sess.reasoning_level || "");
      setDraftPreserveThinking(Boolean(sess.preserve_thinking));
      setDraftChatOnly(Boolean(sess.chat_only));
      setDraftWebEnabled(Boolean(sess.web_enabled));
      setDraftTerminalMode(sess.terminal_mode ?? "advanced");
      setBannerError(null);
      setPreflight(null);
      setStreamingTurn(live?.draft ?? null);
      setPermissionPrompt(live?.permissionPrompt ?? null);
      setWorklogData(null);
      setGraphData(null);
      setTerminalHistory([]);
      dispatchFsm(live ? { type: "RESTORE", state: live.fsm } : { type: "RESET" });
      if (live) setTimeline(live.timeline);

      if (providerChanged) {
        void refreshModels(c, sess.provider, { preferredModelId: sess.active_model_id });
      }

      const load = async () => {
        try {
          const [tr, snaps, arch, scr, pr, wl] = await Promise.all([
            c.getTranscript(sess.id),
            c.listSnapshots(sess.id),
            c.getArchives(sess.id),
            c.listScratch(sess.id),
            c.getProjectPrompts(sess.workspace_root).catch(() => null),
            c.getWorklog(sess.id).catch(() => null),
          ]);
          if (viewedSessionIdRef.current !== sess.id) return;
          if (!live) setTimeline(buildTimelineFromMessages(tr.messages));
          setSnapshots(snaps);
          setArchivesData(arch);
          setScratchData(scr);
          if (pr) setProjectPrompts(pr);
          if (wl) setWorklogData(wl);
          const sessModelMeta =
            findMatchingModel(modelsRef.current, effectiveSessModel) ?? activeModelMeta;
          setTelemetry(
            buildDefaultTelemetry(sess, settings?.soft_token_cap ?? 10000, sessModelMeta),
          );
        } catch (err) {
          ifViewed(sess.id, setBannerError)(err instanceof Error ? err.message : String(err));
        }
      };
      sessionLoadRef.current = load();
      await sessionLoadRef.current;
    },
    [provider, models, activeModelMeta, settings?.soft_token_cap, refreshModels],
  );

  // Boot connection
  useEffect(() => {
    let cancelled = false;
    async function boot() {
      try {
        const conn = await resolveBackendConnection();
        const c = new HarnassClient(conn);
        await c.health();
        if (cancelled) return;
        setClient(c);

        const [loadedSettings, loadedRules, loadedSessions, loadedWorkspaces] = await Promise.all([
          c.getSettings(),
          c.listPermissionRules(),
          c.listSessions(),
          c.listWorkspaces().catch(() => null),
        ]);
        if (cancelled) return;

        const savedWs = window.localStorage.getItem("harnass_workspace") || "";
        const sanitizedSavedWs = savedWs.endsWith("/frontend") ? "" : savedWs;
        const knownWsList = loadedWorkspaces?.workspaces ?? [];
        const matchedSaved = sanitizedSavedWs
          ? knownWsList.find((w) => sameWorkspace(w, sanitizedSavedWs)) || sanitizedSavedWs
          : "";
        let resolvedWorkspace =
          matchedSaved ||
          loadedSessions[0]?.workspace_root ||
          loadedWorkspaces?.workspace_root ||
          "";
        if (!resolvedWorkspace) {
          const wsInfo = await c.listWorkspaceFiles(undefined, "");
          resolvedWorkspace = wsInfo.workspace_root;
        }
        if (cancelled) return;
        const normResolved = normalizeWorkspacePath(resolvedWorkspace) || resolvedWorkspace;
        setWorkspaceRoot(normResolved);
        window.localStorage.setItem("harnass_workspace", normResolved);
        const mergedWs = Array.from(
          new Set([
            normResolved,
            ...knownWsList.map(normalizeWorkspacePath),
            ...loadedSessions.map((s) => normalizeWorkspacePath(s.workspace_root)),
          ].filter(Boolean)),
        );
        setWorkspaces(mergedWs);

        const [loadedSkills, loadedProjectPrompts] = await Promise.all([
          c.listSkills(normResolved),
          c.getProjectPrompts(normResolved).catch(() => null),
        ]);
        if (cancelled) return;

        setSettings(loadedSettings);
        setDraftTerminalMode(loadedSettings.terminal_mode ?? "advanced");
        setProjectPrompts(loadedProjectPrompts);
        setRules(loadedRules);
        setSessions(loadedSessions);
        setSkills(loadedSkills);

        const wsSessions = loadedSessions.filter((s) =>
          sameWorkspace(s.workspace_root, normResolved),
        );
        const initialProvider =
          wsSessions[0]?.provider ?? loadedSettings.default_provider ?? "lmstudio";
        setProvider(initialProvider);
        await refreshModels(c, initialProvider);

        if (wsSessions.length > 0) {
          await loadSessionDetails(c, wsSessions[0]);
        }
      } catch (err) {
        if (!cancelled) {
          setBootError(err instanceof Error ? err.message : String(err));
        }
      }
    }
    void boot();
    return () => {
      cancelled = true;
    };
  }, []);

  const refreshSessionsList = useCallback(async (c: HarnassClient) => {
    const list = await c.listSessions();
    setSessions(list);
    return list;
  }, []);

  const switchWorkspace = useCallback(
    async (rawWs: string, opts?: { register?: boolean }) => {
      if (!client) return;
      let canonicalWs = normalizeWorkspacePath(rawWs) || rawWs.trim();
      if (!canonicalWs) return;
      if (opts?.register) {
        const wsResp = await client.addWorkspace(canonicalWs);
        canonicalWs = normalizeWorkspacePath(wsResp.workspace_root) || wsResp.workspace_root;
        setWorkspaces(wsResp.workspaces.map(normalizeWorkspacePath));
      } else {
        setWorkspaces((prev) =>
          Array.from(new Set([canonicalWs, ...prev.map(normalizeWorkspacePath)].filter(Boolean))),
        );
      }

      setWorkspaceRoot(canonicalWs);
      window.localStorage.setItem("harnass_workspace", canonicalWs);
      setBannerError(null);

      const [updatedSkills, updatedPrompts, allSessions] = await Promise.all([
        client.listSkills(canonicalWs),
        client.getProjectPrompts(canonicalWs).catch(() => null),
        refreshSessionsList(client),
      ]);
      setSkills(updatedSkills);
      setProjectPrompts(updatedPrompts);

      const wsSessions = allSessions.filter((s) =>
        sameWorkspace(s.workspace_root, canonicalWs),
      );
      if (wsSessions.length > 0) {
        await loadSessionDetails(client, wsSessions[0]);
      } else {
        resetActiveChatView();
      }
    },
    [client, refreshSessionsList, loadSessionDetails, resetActiveChatView],
  );

  const handleDeleteSession = useCallback(
    async (sessionId: string) => {
      if (!client) return;
      try {
        await client.deleteSession(sessionId);
        const remaining = await refreshSessionsList(client);
        const wsInfo = await client.listWorkspaces().catch(() => null);
        if (wsInfo) {
          setWorkspaces(wsInfo.workspaces.map(normalizeWorkspacePath));
        }
        if (activeSession?.id === sessionId) {
          const nextInWs = remaining.find((s) =>
            sameWorkspace(s.workspace_root, workspaceRoot),
          );
          if (nextInWs) {
            await loadSessionDetails(client, nextInWs);
          } else {
            resetActiveChatView();
          }
        }
      } catch (err) {
        setBannerError(err instanceof Error ? err.message : String(err));
      }
    },
    [client, activeSession?.id, workspaceRoot, refreshSessionsList, loadSessionDetails, resetActiveChatView],
  );

  const handleRemoveWorkspace = useCallback(
    async (wsPath: string) => {
      if (!client) return;
      try {
        const res = await client.removeWorkspace(wsPath, true);
        const remainingSessions = await refreshSessionsList(client);
        const nextList = res.workspaces.map(normalizeWorkspacePath);
        setWorkspaces(nextList);
        if (sameWorkspace(wsPath, workspaceRoot)) {
          const fallback =
            nextList.find((w) => !sameWorkspace(w, wsPath)) ||
            normalizeWorkspacePath(res.workspace_root);
          if (fallback && !sameWorkspace(fallback, wsPath)) {
            await switchWorkspace(fallback);
          } else if (remainingSessions.length === 0) {
            resetActiveChatView();
          }
        }
      } catch (err) {
        setBannerError(err instanceof Error ? err.message : String(err));
      }
    },
    [client, workspaceRoot, refreshSessionsList, switchWorkspace, resetActiveChatView],
  );

  const handleCreateSession = useCallback(
    async (overrideWorkspace?: string): Promise<SessionInfo | null> => {
      if (!client) return null;
      try {
        const ws = normalizeWorkspacePath(overrideWorkspace || workspaceRoot || ".") || ".";
        const modelId =
          activeModelId || pickPreferredModel(modelsRef.current)?.model_id || "local-model";
        const created = await client.createSession({
          workspace_root: ws,
          title: "New Session",
          provider,
          active_model_id: modelId,
          web_enabled: activeSession?.web_enabled ?? draftWebEnabled,
          chat_only: activeSession?.chat_only ?? draftChatOnly,
          terminal_mode: activeSession?.terminal_mode ?? draftTerminalMode,
          reasoning_mode:
            draftReasoningLevel && !["off", "none", "low"].includes(draftReasoningLevel)
              ? "think"
              : "fast",
          reasoning_level: draftReasoningLevel,
          preserve_thinking: draftPreserveThinking,
          rollover_mode: settings?.rollover_mode ?? "auto",
        });
        setWorkspaces((prev) =>
          Array.from(new Set([normalizeWorkspacePath(created.workspace_root), ...prev].filter(Boolean))),
        );
        await refreshSessionsList(client);
        await loadSessionDetails(client, created);
        const [updatedSkills, updatedPrompts] = await Promise.all([
          client.listSkills(created.workspace_root),
          client.getProjectPrompts(created.workspace_root).catch(() => null),
        ]);
        setSkills(updatedSkills);
        if (updatedPrompts) setProjectPrompts(updatedPrompts);
        return created;
      } catch (err) {
        setBannerError(err instanceof Error ? err.message : String(err));
        return null;
      }
    },
    [client, workspaceRoot, activeModelId, models, provider, activeSession?.web_enabled, activeSession?.chat_only, activeSession?.terminal_mode, draftWebEnabled, draftTerminalMode, draftReasoningLevel, draftPreserveThinking, draftChatOnly, settings, refreshSessionsList, loadSessionDetails],
  );

  const ensureSession = useCallback(async (): Promise<SessionInfo | null> => {
    if (activeSession) return activeSession;
    return handleCreateSession();
  }, [activeSession, handleCreateSession]);

  const handleStopStream = useCallback(async () => {
    const sessionId = viewedSessionIdRef.current;
    const live = sessionId ? liveTurnsRef.current.get(sessionId) : undefined;
    if (!client || !sessionId || !live) return;
    live.controller.abort();
    dispatchFsm({ type: "USER_ABORT" });
    try {
      await client.abortSession(sessionId);
    } catch {
      // Ignore abort race if already completed
    }
  }, [client]);

  useEffect(() => {
    if (!settingsOpen || !client) return;
    void refreshModels(client, providerRef.current, { syncSessionPlaceholder: true });
    void client
      .getProjectPrompts(workspaceRoot && workspaceRoot !== "." ? workspaceRoot : undefined)
      .then(setProjectPrompts)
      .catch(() => {});
  }, [settingsOpen, client, workspaceRoot, refreshModels]);

  // Keep model load indicator live when LM Studio / Unsloth Studio starts or loads a model later
  useEffect(() => {
    if (!client) return;
    const syncModels = () => {
      if (liveTurnsRef.current.size > 0 || document.visibilityState === "hidden") return;
      void refreshModels(client, providerRef.current, { syncSessionPlaceholder: true });
    };
    const timer = window.setInterval(syncModels, 15000);
    const onFocus = () => syncModels();
    const onVisible = () => {
      if (document.visibilityState === "visible") syncModels();
    };
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [client, refreshModels]);

  // Global keyboard shortcuts: Esc abort / modal close, Ctrl+K Command Palette
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((v) => !v);
        return;
      }
      if (e.key === "Escape") {
        if (paletteOpen) {
          setPaletteOpen(false);
          return;
        }
        if (settingsOpen) {
          setSettingsOpen(false);
          return;
        }
        if (skillsOpen) {
          setSkillsOpen(false);
          return;
        }
        if (isTurnActive(fsm.phase)) {
          e.preventDefault();
          void handleStopStream();
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [paletteOpen, settingsOpen, skillsOpen, fsm.phase, handleStopStream]);

  const handleSendMessage = useCallback(
    async (text: string, opts?: { planMode?: boolean; forcedSkill?: string }) => {
      if (!client || isTurnActive(fsm.phase)) return;
      if (modelsRef.current.length === 0) {
        await refreshModels(client, providerRef.current, { syncSessionPlaceholder: true });
      }
      // The chat's history has to be on screen before a message is added below it
      await sessionLoadRef.current;
      const history =
        activeSession && viewedSessionIdRef.current === activeSession.id
          ? timelineRef.current
          : [];
      let sess = await ensureSession();
      if (!sess) return;
      const preferredLoaded = pickPreferredModel(modelsRef.current);
      if (sess.active_model_id === "local-model" && preferredLoaded?.is_loaded) {
        try {
          const synced = await client.updateSession(sess.id, {
            active_model_id: preferredLoaded.model_id,
          });
          sess = synced;
          setActiveSession((prev) => (prev?.id === synced.id ? synced : prev));
          setSessions((prev) => prev.map((s) => (s.id === synced.id ? synced : s)));
        } catch {
          // Keep existing session on transient error
        }
      }

      const targetModel =
        sess.active_model_id && sess.active_model_id !== "local-model"
          ? sess.active_model_id
          : activeModelIdRef.current || sess.active_model_id;
      const modelShort = targetModel.split("/").pop() || targetModel || "model";
      const draftTurn: StreamingTurnState = {
        id: `a_${Date.now()}`,
        modelId: targetModel,
        thinking: "",
        content: "",
        toolItems: [],
        notices: [],
        startedAtMs: performance.now(),
        statusStage: "preparing",
        statusLabel: `Sending prompt to ${modelShort}...`,
        statusStep: 1,
      };

      const controller = new AbortController();
      const live: LiveTurn = {
        controller,
        timeline: [...history, { kind: "user", id: `u_${Date.now()}`, text }],
        draft: draftTurn,
        fsm: chatFsmReducer(initialChatFsmState, { type: "SEND_MESSAGE" }),
        permissionPrompt: null,
      };
      const sessionId = sess.id;
      liveTurnsRef.current.set(sessionId, live);
      markLive(sessionId, "running");
      const isViewed = () => viewedSessionIdRef.current === sessionId;
      if (isViewed()) {
        setBannerError(null);
        stickyScrollRef.current = true;
        setTimeline(live.timeline);
        setStreamingTurn(live.draft);
        dispatchFsm({ type: "SEND_MESSAGE" });
      }

      const dispatchTurn = (event: ChatFsmEvent) => {
        live.fsm = chatFsmReducer(live.fsm, event);
        if (isViewed()) dispatchFsm(event);
      };
      const commitDraft = (updater: (cur: StreamingTurnState) => StreamingTurnState) => {
        live.draft = updater(live.draft);
        if (isViewed()) setStreamingTurn(live.draft);
      };
      const appendEntry = (entry: TimelineEntry) => {
        live.timeline = [...live.timeline, entry];
        if (isViewed()) setTimeline((prev) => [...prev, entry]);
      };

      /** File the answer in its chat. After this, opening the chat loads it from the server. */
      const finishTurn = (
        event: ChatFsmEvent,
        extraNotice?: string,
        streamError?: string,
        cutOff = false,
      ) => {
        if (liveTurnsRef.current.get(sessionId) !== live) return;
        liveTurnsRef.current.delete(sessionId);
        markLive(sessionId, null);
        const { draft } = live;
        const notices = extraNotice ? [...draft.notices, extraNotice] : draft.notices;
        if (
          draft.thinking ||
          draft.content ||
          draft.toolItems.length > 0 ||
          notices.length > 0 ||
          streamError ||
          cutOff
        ) {
          appendEntry({
            kind: "assistant",
            id: draft.id,
            modelId: draft.modelId,
            thinking: draft.thinking,
            thinkingTokens: draft.thinkingTokens,
            durationSec: draft.durationSec,
            content: draft.content,
            toolItems: draft.toolItems,
            notices,
            error: streamError,
            cutOff,
          });
        }
        dispatchTurn(event);
        if (isViewed()) {
          setStreamingTurn(null);
          setPermissionPrompt(null);
          if (streamError) setBannerError(streamError);
        }
      };

      const handleEvent = (ev: SseEvent) => {
        switch (ev.type) {
          case "status": {
            if (ev.data.title && ev.data.title !== sess.title) {
              const nextTitle = ev.data.title;
              setActiveSession((prev) =>
                prev && prev.id === sess.id ? { ...prev, title: nextTitle } : prev,
              );
              setSessions((prev) =>
                prev.map((item) =>
                  item.id === sess.id ? { ...item, title: nextTitle } : item,
                ),
              );
            }
            commitDraft((cur) => {
              const nextStep = ev.data.step ?? cur.statusStep;
              const enteringNewStep =
                ev.data.stage === "prefill" &&
                typeof nextStep === "number" &&
                nextStep > 1 &&
                nextStep !== cur.statusStep;
              return {
                ...cur,
                statusStage: ev.data.stage || cur.statusStage,
                statusLabel: ev.data.label || cur.statusLabel,
                statusStep: nextStep,
                statusKvStatus: ev.data.kv_status ?? cur.statusKvStatus,
                statusPromptTokens: ev.data.prompt_tokens ?? cur.statusPromptTokens,
                needsThinkBreak: enteringNewStep ? Boolean(cur.thinking) : cur.needsThinkBreak,
                needsContentBreak: enteringNewStep ? Boolean(cur.content) : cur.needsContentBreak,
              };
            });
            break;
          }
          case "thinking_delta": {
            dispatchTurn({ type: "SSE_TOKEN" });
            const rawDelta = ev.data.delta || "";
            commitDraft((cur) => {
              const sep =
                cur.needsThinkBreak && cur.thinking && !cur.thinking.endsWith("\n") && !rawDelta.startsWith("\n")
                  ? "\n\n"
                  : "";
              return {
                ...cur,
                thinkingStartedAtMs: cur.thinkingStartedAtMs ?? performance.now(),
                thinkingTokens: undefined,
                needsThinkBreak: false,
                thinking: cur.thinking + sep + rawDelta,
                statusStage: cur.content ? cur.statusStage : "thinking",
                statusLabel: cur.content ? cur.statusLabel : `Thinking (${modelShort})...`,
              };
            });
            break;
          }
          case "content_delta": {
            dispatchTurn({ type: "SSE_TOKEN" });
            const rawDelta = ev.data.delta || "";
            commitDraft((cur) => {
              const sep =
                cur.needsContentBreak && cur.content && !cur.content.endsWith("\n") && !rawDelta.startsWith("\n")
                  ? "\n\n"
                  : "";
              const thinkStart = cur.thinkingStartedAtMs ?? cur.startedAtMs;
              return {
                ...cur,
                durationSec:
                  cur.durationSec ??
                  (cur.thinking ? (performance.now() - thinkStart) / 1000 : undefined),
                needsContentBreak: false,
                content: cur.content + sep + rawDelta,
                statusStage: "responding",
                statusLabel: `Generating response (${modelShort})...`,
              };
            });
            break;
          }
          case "content_recalled": {
            // The model was still thinking; the same text arrives again as thinking
            const { text: thought } = ev.data;
            commitDraft((cur) => ({
              ...cur,
              content: cur.content.endsWith(thought)
                ? cur.content.slice(0, cur.content.length - thought.length)
                : cur.content,
            }));
            break;
          }
          case "tool_call": {
            const call: ToolCallEventData = ev.data;
            dispatchTurn({ type: "SSE_TOOL_CALL", toolName: call.name });
            commitDraft((cur) => {
              const thinkStart = cur.thinkingStartedAtMs ?? cur.startedAtMs;
              return {
                ...cur,
                durationSec:
                  cur.durationSec ??
                  (cur.thinking ? (performance.now() - thinkStart) / 1000 : undefined),
                needsThinkBreak: Boolean(cur.thinking),
                needsContentBreak: Boolean(cur.content),
                toolItems: [...cur.toolItems, { call }],
                statusStage: "tools",
                statusLabel: `Running ${call.name}...`,
              };
            });
            break;
          }
          case "permission_request": {
            const prompt: PermissionPrompt = {
              request_id: ev.data.request_id,
              session_id: sess.id,
              action: ev.data.action,
              target: ev.data.target,
              summary: ev.data.summary,
              risk_level: ev.data.risk_level,
              diff_preview: ev.data.diff_preview ?? undefined,
            };
            live.permissionPrompt = prompt;
            if (isViewed()) setPermissionPrompt(prompt);
            markLive(sessionId, "approval");
            dispatchTurn({ type: "SSE_PERMISSION_REQUEST", prompt });
            commitDraft((cur) => ({
              ...cur,
              statusStage: "approval",
              statusLabel: `Waiting for approval (${ev.data.action})...`,
            }));
            break;
          }
          case "tool_result": {
            // Results arrive once every tool has finished, so no approval can still be open.
            // It may have been answered by a timeout rather than by the user.
            if (live.permissionPrompt) {
              live.permissionPrompt = null;
              if (isViewed()) setPermissionPrompt(null);
              markLive(sessionId, "running");
            }
            dispatchTurn({ type: "SSE_TOOL_RESULT" });
            const res = ev.data;
            let wasFsEdit = res.tool_name === "fs_edit";
            commitDraft((cur) => {
              let matched = false;
              const updated = cur.toolItems.map((item) => {
                if (
                  !matched &&
                  ((res.tool_call_id && item.call.id === res.tool_call_id) ||
                    (!item.result && item.call.name === res.tool_name))
                ) {
                  matched = true;
                  if (item.call.name === "fs_edit") wasFsEdit = true;
                  return { ...item, result: res };
                }
                return item;
              });
              if (!matched) {
                updated.push({
                  call: {
                    id: res.tool_call_id || `res_${Date.now()}`,
                    name: res.tool_name || "tool",
                    arguments: {},
                  },
                  result: res,
                });
              }
              return { ...cur, toolItems: updated };
            });
            if (res.ok && (wasFsEdit || res.output?.includes("snapshot=step_"))) {
              void client
                .listSnapshots(sessionId)
                .then(ifViewed(sessionId, setSnapshots))
                .catch(() => {});
            }
            break;
          }
          case "terminal_delta": {
            if (ev.data.delta && isViewed()) {
              setTerminalHistory((prev) => [...prev, ev.data.delta]);
            }
            break;
          }
          case "rollover": {
            const out = ev.data;
            if (out.triggered) {
              appendEntry({
                kind: "divider",
                id: `roll_${Date.now()}`,
                text: `Context rollover (${out.kind}): ${out.before_tokens} -> ${out.after_tokens} tok (${out.chunk?.chunk_name || "archived"})`,
              });
              void client
                .getArchives(sessionId)
                .then(ifViewed(sessionId, setArchivesData))
                .catch(() => {});
            } else if (out.kind === "suggested") {
              commitDraft((cur) => ({
                ...cur,
                notices: [
                  ...cur.notices,
                  `10k hot cap reached (${out.before_tokens} tok) — use /checkpoint or /compress when ready.`,
                ],
              }));
            }
            break;
          }
          case "skill_routed": {
            commitDraft((cur) => ({
              ...cur,
              notices: [...cur.notices, `Skill routed: ${ev.data.name} (${ev.data.source})`],
            }));
            break;
          }
          case "mistake_reflection": {
            commitDraft((cur) => ({
              ...cur,
              notices: [
                ...cur.notices,
                `Reflection (${ev.data.tool}): ${ev.data.error}`,
              ],
            }));
            break;
          }
          case "doom_loop": {
            commitDraft((cur) => ({
              ...cur,
              notices: [...cur.notices, `Loop guard: ${ev.data.message || "repeated pattern halted"}`],
            }));
            break;
          }
          case "worklog_appended": {
            void client
              .getWorklog(sessionId)
              .then(ifViewed(sessionId, setWorklogData))
              .catch(() => {});
            break;
          }
          case "telemetry": {
            if (isViewed()) setTelemetry(ev.data);
            const stepThink = ev.data.thinking_tokens;
            if (typeof stepThink === "number" && stepThink > 0) {
              commitDraft((cur) => {
                const total = (cur.reportedThinkingTokens ?? 0) + stepThink;
                return {
                  ...cur,
                  reportedThinkingTokens: total,
                  thinkingTokens: total,
                };
              });
            }
            break;
          }
          case "done": {
            finishTurn({ type: "SSE_DONE" }, undefined, undefined, ev.data.cut_off);
            void Promise.all([
              client.listSnapshots(sessionId).then(ifViewed(sessionId, setSnapshots)),
              refreshSessionsList(client).then((fresh) => {
                const updated = fresh.find((item) => item.id === sessionId);
                if (updated && isViewed()) {
                  setActiveSession(updated);
                }
              }),
              client.listScratch(sessionId).then(ifViewed(sessionId, setScratchData)),
            ]).catch(() => {});
            break;
          }
          case "aborted": {
            finishTurn({ type: "SSE_ABORTED" }, "Aborted by user");
            break;
          }
          case "error": {
            const msg = ev.data.message || "Stream error";
            finishTurn({ type: "SSE_ERROR", message: msg }, undefined, msg);
            break;
          }
        }
      };

      try {
        await client.streamChat(
          sessionId,
          {
            message: text,
            engine_context_length: activeModelMeta?.context_length ?? undefined,
            plan_mode: opts?.planMode ?? false,
            skill: opts?.forcedSkill ?? undefined,
            reasoning_mode: sess.reasoning_mode,
            reasoning_level: (sess.reasoning_level ?? draftReasoningLevel) || undefined,
            preserve_thinking: sess.preserve_thinking ?? draftPreserveThinking,
            chat_only: sess.chat_only ?? draftChatOnly,
          },
          handleEvent,
          controller.signal,
        );
        // Does nothing when the stream ended properly, with a done, aborted or error event
        const cutOff = "The connection closed before the answer was finished.";
        finishTurn({ type: "SSE_ERROR", message: cutOff }, undefined, cutOff);
      } catch (err) {
        if (controller.signal.aborted) {
          finishTurn({ type: "SSE_ABORTED" }, "Aborted by user");
        } else {
          const msg = err instanceof Error ? err.message : String(err);
          finishTurn({ type: "SSE_ERROR", message: msg }, undefined, msg);
        }
      }
    },
    [client, fsm.phase, activeSession, ensureSession, activeModelMeta?.context_length, draftReasoningLevel, draftPreserveThinking, draftChatOnly, refreshSessionsList],
  );

  const handleResolvePermission = useCallback(
    async (scope: ApprovalScope, note?: string) => {
      if (!client || !permissionPrompt) return;
      const { session_id: sessionId, request_id: requestId } = permissionPrompt;
      try {
        await client.resolvePermission(sessionId, requestId, scope, note);
        // The answer may already have moved on to its next request, which must stay open
        const live = liveTurnsRef.current.get(sessionId);
        if (live?.permissionPrompt?.request_id === requestId) {
          live.permissionPrompt = null;
          live.fsm = chatFsmReducer(live.fsm, { type: "PERMISSION_RESOLVED" });
          markLive(sessionId, "running");
          if (viewedSessionIdRef.current === sessionId) {
            setPermissionPrompt(null);
            dispatchFsm({ type: "PERMISSION_RESOLVED" });
          }
        }
        if (scope === "always") {
          void client.listPermissionRules().then(setRules).catch(() => {});
        }
      } catch (err) {
        setBannerError(err instanceof Error ? err.message : String(err));
      }
    },
    [client, permissionPrompt, markLive],
  );

  const handleRestoreSnapshot = useCallback(
    async (stepId: number) => {
      if (!client || !activeSession) return;
      try {
        const res = await client.restoreSnapshot(activeSession.id, stepId);
        if (viewedSessionIdRef.current !== activeSession.id) return;
        setTimeline((prev) => [
          ...prev,
          {
            kind: "divider",
            id: `snap_${Date.now()}`,
            text: `Restored snapshot step_${stepId} (${res.target_path})`,
          },
        ]);
        const snaps = await client.listSnapshots(activeSession.id);
        ifViewed(activeSession.id, setSnapshots)(snaps);
      } catch (err) {
        setBannerError(err instanceof Error ? err.message : String(err));
      }
    },
    [client, activeSession],
  );

  const handleUpdateSessionField = useCallback(
    async (patch: {
      provider?: ProviderType;
      active_model_id?: string;
      web_enabled?: boolean;
      chat_only?: boolean;
      terminal_mode?: TerminalMode;
      reasoning_mode?: ReasoningMode;
      reasoning_level?: string;
      preserve_thinking?: boolean;
      rollover_mode?: RolloverMode;
    }) => {
      if (patch.reasoning_level !== undefined) {
        setDraftReasoningLevel(patch.reasoning_level);
      }
      if (patch.preserve_thinking !== undefined) {
        setDraftPreserveThinking(patch.preserve_thinking);
      }
      if (patch.chat_only !== undefined) {
        setDraftChatOnly(patch.chat_only);
      }
      if (patch.web_enabled !== undefined) {
        setDraftWebEnabled(patch.web_enabled);
      }
      if (patch.terminal_mode !== undefined) {
        setDraftTerminalMode(patch.terminal_mode);
      }
      if (!client) return;
      const sess = activeSession;
      if (!sess) return;
      const prevModel = sess.active_model_id;
      try {
        const updated = await client.updateSession(sess.id, patch);
        setSessions((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
        if (viewedSessionIdRef.current !== sess.id) return;
        setActiveSession(updated);
        setDraftReasoningLevel(updated.reasoning_level || "");
        setDraftPreserveThinking(Boolean(updated.preserve_thinking));
        setDraftChatOnly(Boolean(updated.chat_only));
        setDraftWebEnabled(Boolean(updated.web_enabled));
        setDraftTerminalMode(updated.terminal_mode ?? "advanced");
        if (patch.active_model_id && patch.active_model_id !== prevModel) {
          setTimeline((prev) => [
            ...prev,
            {
              kind: "divider",
              id: `model_${Date.now()}`,
              text: `Model switched: ${prevModel} -> ${patch.active_model_id} (KV warm handoff active)`,
            },
          ]);
        }
      } catch (err) {
        setBannerError(err instanceof Error ? err.message : String(err));
      }
    },
    [client, activeSession],
  );

  const handleCheckpoint = useCallback(
    async (note = "") => {
      if (!client) return;
      const sess = await ensureSession();
      if (!sess) return;
      try {
        const res = await client.checkpoint(sess.id, note);
        if (viewedSessionIdRef.current !== sess.id) return;
        setTimeline((prev) => [
          ...prev,
          {
            kind: "divider",
            id: `ckpt_${Date.now()}`,
            text: `Checkpoint archived · ${res.before_tokens} -> ${res.after_tokens} hot tokens`,
          },
        ]);
        const [arch, wl] = await Promise.all([
          client.getArchives(sess.id),
          client.getWorklog(sess.id),
        ]);
        ifViewed(sess.id, setArchivesData)(arch);
        ifViewed(sess.id, setWorklogData)(wl);
        setTelemetry((t) => ({
          ...(t ?? buildDefaultTelemetry(sess, settings?.soft_token_cap ?? 10000, activeModelMeta)),
          hot_tokens_estimate: res.after_tokens,
        }));
      } catch (err) {
        setBannerError(err instanceof Error ? err.message : String(err));
      }
    },
    [client, ensureSession],
  );

  const handleCompress = useCallback(async () => {
    if (!client) return;
    const sess = await ensureSession();
    if (!sess) return;
    try {
      const res = await client.compress(sess.id);
      if (viewedSessionIdRef.current !== sess.id) return;
      setTimeline((prev) => [
        ...prev,
        {
          kind: "divider",
          id: `comp_${Date.now()}`,
          text: `Context compressed · ${res.before_tokens} -> ${res.after_tokens} hot tokens`,
        },
      ]);
      const arch = await client.getArchives(sess.id);
      ifViewed(sess.id, setArchivesData)(arch);
      setTelemetry((t) => ({
        ...(t ?? buildDefaultTelemetry(sess, settings?.soft_token_cap ?? 10000, activeModelMeta)),
        hot_tokens_estimate: res.after_tokens,
      }));
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : String(err));
    }
  }, [client, ensureSession]);

  const openInspectorTab = useCallback(
    async (tab: DrawerTab) => {
      setDrawerOpen(true);
      setDrawerTab(tab);
      if (!client || !activeSession) return;
      const { id } = activeSession;
      if (tab === "worklog") {
        void client.getWorklog(id).then(ifViewed(id, setWorklogData)).catch(() => {});
      } else if (tab === "graph") {
        void client.getGraph(id).then(ifViewed(id, setGraphData)).catch(() => {});
      } else if (tab === "archives") {
        void Promise.all([
          client.getArchives(id).then(ifViewed(id, setArchivesData)),
          client.listScratch(id).then(ifViewed(id, setScratchData)),
        ]).catch(() => {});
      }
    },
    [client, activeSession],
  );

  const handleExportMarkdown = useCallback(() => {
    const lines: string[] = [
      `# harnassLLM Transcript — ${activeSession?.title || "Session"}`,
      `- Workspace: ${workspaceRoot}`,
      `- Model: ${activeModelId}`,
      "",
    ];
    for (const item of timeline) {
      if (item.kind === "divider") {
        lines.push(`---\n*${item.text}*\n`);
      } else if (item.kind === "user") {
        lines.push(`## User\n${item.text}\n`);
      } else {
        lines.push(`## Assistant${item.modelId ? ` (${item.modelId})` : ""}`);
        if (item.thinking) lines.push(`<details><summary>Reasoning</summary>\n\n${item.thinking}\n</details>\n`);
        for (const t of item.toolItems) {
          lines.push(`- Tool \`${t.call.name}\`: ${t.result?.ok ? "ok" : "error"}`);
        }
        if (item.content) lines.push(`\n${item.content}\n`);
      }
    }
    const blob = new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `harnass-${activeSession?.id || "session"}.md`;
    a.click();
    URL.revokeObjectURL(url);
  }, [activeSession, workspaceRoot, activeModelId, timeline]);

  const handleSlashAction = useCallback(
    async (cmd: string, arg: string) => {
      if (!client) return;
      switch (cmd) {
        case "/checkpoint":
          await handleCheckpoint(arg);
          break;
        case "/compress":
          await handleCompress();
          break;
        case "/web": {
          const next = !(activeSession?.web_enabled ?? draftWebEnabled);
          await handleUpdateSessionField({ web_enabled: next });
          break;
        }
        case "/chat": {
          const next = !(activeSession?.chat_only ?? draftChatOnly);
          await handleUpdateSessionField({ chat_only: next });
          break;
        }
        case "/graph": {
          setDrawerOpen(true);
          setDrawerTab("graph");
          const sess = await ensureSession();
          if (sess) {
            await client.refreshGraph(sess.id);
            const g = await client.getGraph(sess.id);
            setGraphData(g);
          }
          break;
        }
        case "/clear":
          await handleCreateSession();
          break;
        case "/export":
          handleExportMarkdown();
          break;
        case "/skill":
          setSkillsOpen(true);
          break;
        case "/plan":
          setTimeline((prev) => [
            ...prev,
            {
              kind: "divider",
              id: `plan_hint_${Date.now()}`,
              text: "Usage: /plan <task description> to plan before editing.",
            },
          ]);
          break;
      }
    },
    [
      client,
      handleCheckpoint,
      handleCompress,
      activeSession?.web_enabled,
      activeSession?.chat_only,
      draftWebEnabled,
      draftChatOnly,
      handleUpdateSessionField,
      ensureSession,
      handleCreateSession,
      handleExportMarkdown,
    ],
  );

  const paletteActions: PaletteAction[] = useMemo(
    () => [
      {
        id: "new_session",
        label: "New Session",
        hint: "/clear",
        run: () => void handleCreateSession(),
      },
      {
        id: "checkpoint",
        label: "Checkpoint Subtask (~1.5k hot window)",
        hint: "/checkpoint",
        run: () => void handleCheckpoint(),
      },
      {
        id: "compress",
        label: "Compress Context (~2.8k hot window)",
        hint: "/compress",
        run: () => void handleCompress(),
      },
      {
        id: "toggle_web",
        label: `Toggle Web Search (${(activeSession?.web_enabled ?? draftWebEnabled) ? "ON -> OFF" : "OFF -> ON"})`,
        hint: "/web",
        run: () => void handleSlashAction("/web", ""),
      },
      {
        id: "toggle_chat_only",
        label: `Toggle Chat-Only Mode (${(activeSession?.chat_only ?? draftChatOnly) ? "ON -> OFF" : "OFF -> ON"})`,
        hint: "/chat",
        run: () => void handleSlashAction("/chat", ""),
      },
      {
        id: "graph_tab",
        label: "Open Graphify AST Map & Rebuild",
        hint: "/graph",
        run: () => void handleSlashAction("/graph", ""),
      },
      {
        id: "worklog_tab",
        label: "Inspect Worklog & Model Handoff",
        run: () => void openInspectorTab("worklog"),
      },
      {
        id: "archives_tab",
        label: "Browse Context Archives & Scratch Logs",
        run: () => void openInspectorTab("archives"),
      },
      {
        id: "terminal_tab",
        label: "Open Isolated PTY Drawer Terminal",
        run: () => void openInspectorTab("terminal"),
      },
      {
        id: "export_md",
        label: "Export Transcript as Markdown",
        hint: "/export",
        run: handleExportMarkdown,
      },
      {
        id: "open_skills",
        label: "Edit Markdown Skills (.md)",
        run: () => setSkillsOpen(true),
      },
      {
        id: "open_settings",
        label: "Open Engine & Safety Settings",
        run: () => openSettingsAt(null),
      },
      {
        id: "toggle_theme",
        label: `Switch Theme (${theme === "light" ? "Dark" : "Light"})`,
        run: () => setTheme((t) => (t === "light" ? "dark" : "light")),
      },
    ],
    [
      handleCreateSession,
      handleCheckpoint,
      handleCompress,
      activeSession?.web_enabled,
      activeSession?.chat_only,
      draftWebEnabled,
      draftChatOnly,
      handleSlashAction,
      openInspectorTab,
      handleExportMarkdown,
      theme,
    ],
  );

  const handleLoadModel = useCallback(
    async (targetModelId: string) => {
      if (!client) return;
      setLoadingModelId(targetModelId);
      setBannerError(null);
      try {
        const list = await client.loadModel(provider, targetModelId, 24576);
        setModels(list);
        const matched = findMatchingModel(list, targetModelId);
        if (matched) {
          setActiveModelId(matched.model_id);
        }
      } catch (err) {
        setBannerError(err instanceof Error ? err.message : String(err));
      } finally {
        setLoadingModelId(null);
      }
    },
    [client, provider],
  );

  if (bootError) {
    return (
      <div
        style={{
          maxWidth: 520,
          margin: "80px auto",
          padding: 20,
          border: "1px solid var(--border-strong)",
          borderRadius: 10,
          background: "var(--bg-elevated)",
        }}
      >
        <h2 style={{ marginTop: 0 }}>Daemon connection failed</h2>
        <p className="mono" style={{ fontSize: 12.5, color: "var(--err)" }}>
          {bootError}
        </p>
        <button
          type="button"
          className="icon-btn primary"
          onClick={() => window.location.reload()}
        >
          Retry connection
        </button>
      </div>
    );
  }

  const hotTokens = telemetry?.hot_tokens_estimate ?? activeSession?.last_prompt_tokens ?? 0;
  const softCap = telemetry?.soft_token_cap ?? settings?.soft_token_cap ?? 10000;
  const capPct = Math.min(100, Math.round((hotTokens / Math.max(1, softCap)) * 100));

  return (
    <div className={`app-shell ${drawerOpen ? "with-drawer" : ""}`}>
      <Sidebar
        workspaces={workspaces}
        workspaceRoot={workspaceRoot}
        onSelectWorkspace={(ws) => {
          void switchWorkspace(ws);
        }}
        onDeleteWorkspace={handleRemoveWorkspace}
        sessions={sessions}
        activeSessionId={activeSession?.id ?? null}
        liveStatus={liveStatus}
        onSelectSession={(s) => {
          if (client) void loadSessionDetails(client, s);
        }}
        onNewSession={(ws) => void handleCreateSession(ws)}
        onDeleteSession={handleDeleteSession}
        onOpenWorkspaceSettings={() => openSettingsAt("workspace")}
        onOpenSkills={() => setSkillsOpen(true)}
        onOpenSettings={() => openSettingsAt(null)}
        theme={theme}
        onToggleTheme={() => setTheme((t) => (t === "light" ? "dark" : "light"))}
      />

      <main className="main-pane">
        <header className="topbar">
          {(() => {
            const effModel = activeModelId || activeSession?.active_model_id || "";
            const caps = getModelCapabilities(effModel, activeModelMeta);
            const effLevel = resolveEffectiveReasoningLevel(
              caps.reasoningLevels,
              activeSession?.reasoning_level ?? draftReasoningLevel,
              activeSession?.reasoning_mode ?? "fast",
              caps.defaultReasoningLevel,
            );
            const effPreserve = activeSession?.preserve_thinking ?? draftPreserveThinking;
            const loadLabel = modelsError
              ? "Offline"
              : activeModelMeta
                ? activeModelMeta.is_loaded
                  ? "Loaded"
                  : "On-Disk"
                : models.length > 0
                  ? "Not Loaded"
                  : "Preset";
            const pillStatusClass =
              !modelsError && activeModelMeta?.is_loaded ? "ok" : "warn";
            const pillTitle = modelsError
              ? `Provider offline (${provider}) — launch LM Studio / Unsloth Studio or click to configure`
              : effModel
                ? `Active model: ${effModel} (${loadLabel}) · Click to change in Settings`
                : "No model loaded · Click to select or load in Settings";
            const liveKv =
              streamingTurn?.statusKvStatus ?? telemetry?.kv_cache_status ?? "Cold";
            const engineCtx =
              activeModelMeta?.context_length ?? telemetry?.engine_context_length ?? null;

            return (
              <>
                <div className="topbar-row">
                  <div className="topbar-identity">
                    <span
                      className="topbar-title"
                      title={activeSession?.title || "harnassLLM"}
                    >
                      {activeSession?.title || "harnassLLM"}
                    </span>
                    <button
                      type="button"
                      className="pill mono topbar-pill-btn"
                      onClick={() => openSettingsAt("workspace")}
                      title={`Workspace: ${workspaceRoot} (click to change location in Settings)`}
                    >
                      <Folder size={11} />
                      {workspaceDisplayName(workspaceRoot)}
                    </button>
                    <button
                      type="button"
                      className={`pill mono topbar-pill-btn ${pillStatusClass}`}
                      onClick={() => openSettingsAt("provider")}
                      title={pillTitle}
                    >
                      {effModel
                        ? `${effModel.split("/").pop()} · ${loadLabel}`
                        : modelsError
                          ? `${provider} · Offline`
                          : "No Model · Load"}
                    </button>
                  </div>

                  <div className="topbar-actions">
                    <button
                      type="button"
                      className="icon-btn"
                      onClick={() => void handleCheckpoint()}
                      title="Archive completed subtask & reset hot window"
                    >
                      <Layers size={13} />
                      Checkpoint
                    </button>
                    <button
                      type="button"
                      className="icon-btn"
                      onClick={() => void handleCompress()}
                      title="Compress oldest turns to chunk archive"
                    >
                      <Archive size={13} />
                      Compress
                    </button>
                    <button
                      type="button"
                      className="icon-btn"
                      onClick={handleExportMarkdown}
                      title="Export transcript Markdown"
                    >
                      <Download size={13} />
                    </button>
                    <button
                      type="button"
                      className="icon-btn"
                      onClick={() => setPaletteOpen(true)}
                      title="Command Palette (Ctrl+K)"
                    >
                      <Command size={13} />
                    </button>
                    <button
                      type="button"
                      className="icon-btn"
                      onClick={() => setDrawerOpen((v) => !v)}
                      aria-label="Toggle Inspector"
                    >
                      {drawerOpen ? <PanelRightClose size={14} /> : <PanelRightOpen size={14} />}
                      Inspector
                    </button>
                  </div>
                </div>

                <div className="telemetry-strip">
                  <span className="pill mono" title="Active reasoning mode and preserve_thinking">
                    {caps.reasoningUiMode === "slider"
                      ? `Effort: ${effLevel}`
                      : `Thinking: ${effLevel === "off" ? "OFF" : "ON"}`}
                    {effPreserve ? " · Preserve" : ""}
                  </span>
                  {(activeSession?.chat_only ?? draftChatOnly) && (
                    <span
                      className="pill ok mono"
                      title="Chat-Only mode: minimal system prompt, workspace/terminal tools disabled"
                    >
                      Chat-Only
                    </span>
                  )}
                  <span className="pill mono">
                    Hot: {hotTokens.toLocaleString()} / {softCap.toLocaleString()}
                  </span>
                  <div
                    className="telemetry-bar-track"
                    title={`${capPct}% of 10k hot context cap`}
                  >
                    <div className="telemetry-bar-fill" style={{ width: `${capPct}%` }} />
                  </div>
                  {engineCtx && (
                    <span className="pill mono">
                      Engine: {Math.round(engineCtx / 1024)}k
                    </span>
                  )}
                  <span className="pill mono">KV: {liveKv}</span>
                  {typeof telemetry?.gen_tok_s === "number" && (
                    <span className="pill mono">
                      {telemetry.prefill_tok_s ? `${telemetry.prefill_tok_s}p / ` : ""}
                      {telemetry.gen_tok_s} g/s
                    </span>
                  )}
                </div>
              </>
            );
          })()}
        </header>

        {bannerError && (
          <div
            style={{
              padding: "8px 18px",
              background: "var(--err-subtle)",
              color: "var(--err)",
              borderBottom: "1px solid var(--border-hairline)",
              fontSize: 12.5,
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
            }}
          >
            <span className="mono">{bannerError}</span>
            <button
              type="button"
              className="icon-btn"
              onClick={() => setBannerError(null)}
            >
              Dismiss
            </button>
          </div>
        )}

        <div
          ref={chatScrollRef}
          className="chat-scroll"
          onScroll={(e) => {
            stickyScrollRef.current = isNearScrollBottom(e.currentTarget);
          }}
        >
          <ErrorBoundary title="Conversation Timeline">
            <div className="chat-column">
              {timeline.length === 0 && !streamingTurn && (
                <div className="welcome-card">
                  <div style={{ fontWeight: 600, fontSize: 15 }}>
                    {(activeSession?.chat_only ?? draftChatOnly)
                      ? "Ready for lean conversational chat"
                      : "Ready for local 26B–36B MoE coding"}
                  </div>
                  <div style={{ color: "var(--text-secondary)", fontSize: 13.5 }}>
                    {(activeSession?.chat_only ?? draftChatOnly) ? (
                      <>
                        Chat-Only mode uses a minimal prompt with workspace and terminal tools
                        off. Ask anything directly, or toggle <code className="mono">Web</code> if
                        you need live search.
                      </>
                    ) : (
                      <>
                        Static prompt stays lean (~280 tokens, KV-cached). Type a task below,
                        reference files with <code className="mono">@path</code>, or press{" "}
                        <code className="mono">Ctrl+K</code> for commands.
                      </>
                    )}
                  </div>
                  <div className="starter-chips">
                    {((activeSession?.chat_only ?? draftChatOnly)
                      ? [
                          "Explain this concept simply",
                          "Help me brainstorm options",
                          "Draft a concise email",
                        ]
                      : [
                          "Explore this repo architecture",
                          "/plan Fix failing tests safely",
                          "Run existing tests via exec_cmd",
                        ]
                    ).map((promptText) => (
                      <button
                        key={promptText}
                        type="button"
                        className="starter-chip"
                        onClick={() =>
                          setExternalDraft({ id: Date.now(), text: promptText })
                        }
                      >
                        {promptText}
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {timeline.map((entry, idx) => (
                <HistoryEntryRow
                  key={entry.id}
                  entry={entry}
                  snapshotsByStep={snapshotsByStep}
                  onRestoreSnapshot={(stepId) => void handleRestoreSnapshot(stepId)}
                  onContinue={
                    idx === timeline.length - 1 && !streamingTurn
                      ? () => void handleSendMessage("Continue exactly where you stopped.")
                      : undefined
                  }
                />
              ))}

              {streamingTurn && (
                <div className="turn-block">
                  {streamingTurn.notices.map((note, idx) => (
                    <div key={idx} className="pill" style={{ alignSelf: "flex-start" }}>
                      <Sparkles size={11} />
                      <span>{note}</span>
                    </div>
                  ))}
                  {streamingTurn.thinking && (
                    <ThoughtAccordion
                      thinking={streamingTurn.thinking}
                      durationSec={streamingTurn.durationSec}
                      thinkingTokens={streamingTurn.thinkingTokens}
                    />
                  )}
                  {streamingTurn.toolItems.map((item, idx) => {
                    const match = item.result?.output?.match(/snapshot=step_(\d+)/);
                    const snap = match ? snapshotsByStep.get(Number(match[1])) : undefined;
                    return (
                      <ToolEventRow
                        key={item.call.id || `live_t_${idx}`}
                        item={item}
                        matchingSnapshot={snap}
                        onRestoreSnapshot={(stepId) => void handleRestoreSnapshot(stepId)}
                      />
                    );
                  })}
                  {streamingTurn.content && <MarkdownCanvas content={streamingTurn.content} />}
                  <TurnActivityBar
                    stage={streamingTurn.statusStage}
                    label={streamingTurn.statusLabel}
                    startedAtMs={streamingTurn.startedAtMs}
                    step={streamingTurn.statusStep}
                    kvStatus={streamingTurn.statusKvStatus}
                    promptTokens={streamingTurn.statusPromptTokens}
                    thinking={streamingTurn.thinking}
                  />
                </div>
              )}

              {permissionPrompt && (
                <PermissionBar
                  prompt={permissionPrompt}
                  onResolve={(scope, note) => void handleResolvePermission(scope, note)}
                />
              )}
            </div>
          </ErrorBoundary>
        </div>

        <Composer
          phase={fsm.phase}
          activeModelId={activeModelId || activeSession?.active_model_id || ""}
          activeModelInfo={activeModelMeta}
          reasoningMode={activeSession?.reasoning_mode ?? "fast"}
          reasoningLevel={activeSession?.reasoning_level ?? draftReasoningLevel}
          preserveThinking={activeSession?.preserve_thinking ?? draftPreserveThinking}
          webEnabled={activeSession?.web_enabled ?? draftWebEnabled}
          chatOnly={activeSession?.chat_only ?? draftChatOnly}
          terminalMode={activeSession?.terminal_mode ?? draftTerminalMode}
          skills={skills}
          externalDraft={externalDraft}
          onFetchWorkspaceFiles={async (q) => {
            if (!client) return [];
            const res = await client.listWorkspaceFiles(
              workspaceRoot && workspaceRoot !== "." ? workspaceRoot : undefined,
              q,
            );
            return res.files;
          }}
          onChangeReasoningLevel={(level) => {
            void handleUpdateSessionField({
              reasoning_level: level,
              reasoning_mode: ["off", "none", "low"].includes(level) ? "fast" : "think",
            });
          }}
          onTogglePreserveThinking={() => {
            void handleUpdateSessionField({
              preserve_thinking: !(activeSession?.preserve_thinking ?? draftPreserveThinking),
            });
          }}
          onToggleWeb={() => {
            void handleUpdateSessionField({
              web_enabled: !(activeSession?.web_enabled ?? draftWebEnabled),
            });
          }}
          onToggleChatOnly={() => {
            void handleUpdateSessionField({
              chat_only: !(activeSession?.chat_only ?? draftChatOnly),
            });
          }}
          onChangeTerminalMode={(mode) => {
            void handleUpdateSessionField({ terminal_mode: mode });
          }}
          onSendMessage={(txt, opts) => void handleSendMessage(txt, opts)}
          onSlashAction={(cmd, arg) => void handleSlashAction(cmd, arg)}
          onStopStream={() => void handleStopStream()}
          onOpenPalette={() => setPaletteOpen(true)}
        />
      </main>

      <ContextDrawer
        open={drawerOpen}
        activeTab={drawerTab}
        onSelectTab={(t) => void openInspectorTab(t)}
        onClose={() => setDrawerOpen(false)}
        session={activeSession}
        telemetry={telemetry}
        worklogData={worklogData}
        graphData={graphData}
        archivesData={archivesData}
        scratchData={scratchData}
        terminalHistory={terminalHistory}
        modelOptions={
          models.length > 0
            ? models.map((m) => m.model_id)
            : activeModelId
              ? [activeModelId]
              : []
        }
        onRefreshWorklog={() => {
          if (client && activeSession) {
            void client
              .getWorklog(activeSession.id)
              .then(setWorklogData)
              .catch((err) => setBannerError(err instanceof Error ? err.message : String(err)));
          }
        }}
        onRefreshGraph={() => {
          if (client && activeSession) {
            void client
              .refreshGraph(activeSession.id)
              .then(() => client.getGraph(activeSession.id))
              .then(setGraphData)
              .catch((err) => setBannerError(err instanceof Error ? err.message : String(err)));
          }
        }}
        onRefreshArchives={() => {
          if (client && activeSession) {
            void Promise.all([
              client.getArchives(activeSession.id).then(setArchivesData),
              client.listScratch(activeSession.id).then(setScratchData),
            ]).catch((err) => setBannerError(err instanceof Error ? err.message : String(err)));
          }
        }}
        onReadArchiveChunk={async (name) => {
          if (!client || !activeSession) {
            throw new Error("No active session");
          }
          return client.readArchiveSlice(activeSession.id, name, 1);
        }}
        onReadScratchFile={async (name) => {
          if (!client || !activeSession) {
            throw new Error("No active session");
          }
          return client.readScratchSlice(activeSession.id, name, 1);
        }}
        onCheckpoint={() => void handleCheckpoint()}
        onCompress={() => void handleCompress()}
        onChangeRolloverMode={(mode) => {
          void handleUpdateSessionField({ rollover_mode: mode });
        }}
        onHandoffModel={(targetModel) => {
          setActiveModelId(targetModel);
          void handleUpdateSessionField({ active_model_id: targetModel });
        }}
        onRunTerminalCommand={async (cmd) => {
          if (!client) return;
          const sess = await ensureSession();
          if (!sess) return;
          setTerminalHistory((prev) => [...prev, `\r\n$ ${cmd}\r\n`]);
          try {
            const res = await client.execTerminal(sess.id, cmd);
            const txt = res.ok
              ? res.output || "(ok, no output)\r\n"
              : `ERROR: ${res.error || res.output || "command failed"}\r\n`;
            setTerminalHistory((prev) => [...prev, txt]);
          } catch (err) {
            setTerminalHistory((prev) => [
              ...prev,
              `ERROR: ${err instanceof Error ? err.message : String(err)}\r\n`,
            ]);
          }
        }}
      />

      <CommandPaletteModal
        open={paletteOpen}
        actions={paletteActions}
        onClose={() => setPaletteOpen(false)}
      />

      <SettingsModal
        open={settingsOpen}
        initialSection={settingsSection}
        settings={settings}
        workspaceRoot={workspaceRoot}
        workspaces={workspaces}
        onChangeWorkspace={(ws) => switchWorkspace(ws, { register: true })}
        onRemoveWorkspace={handleRemoveWorkspace}
        onPickFolderDesktop={() => {
          void pickWorkspaceViaDesktopDialog().then((chosen) => {
            if (chosen) {
              void switchWorkspace(chosen, { register: true }).catch((err) => {
                setBannerError(err instanceof Error ? err.message : String(err));
              });
            }
          });
        }}
        provider={provider}
        onChangeProvider={(p) => {
          userPickedModelRef.current = false;
          setPreflight(null);
          setProvider(p);
          if (!client) {
            void handleUpdateSessionField({ provider: p });
            return;
          }
          void refreshModels(client, p).then((list) => {
            const matched = activeModelId ? findMatchingModel(list, activeModelId) : null;
            const nextModel =
              matched?.model_id ?? pickPreferredModel(list)?.model_id;
            return handleUpdateSessionField(
              nextModel ? { provider: p, active_model_id: nextModel } : { provider: p },
            );
          });
        }}
        models={models}
        modelsError={modelsError}
        activeModelId={activeModelId}
        onSelectModel={(modelId) => {
          userPickedModelRef.current = true;
          setPreflight(null);
          setActiveModelId(modelId);
          void handleUpdateSessionField({ active_model_id: modelId });
        }}
        onRefreshModels={() => {
          if (client) void refreshModels(client, provider, { syncSessionPlaceholder: true });
        }}
        loadingModelId={loadingModelId}
        onLoadModel={handleLoadModel}
        projectPrompts={projectPrompts}
        rules={rules}
        preflight={preflight}
        onRunPreflight={() => {
          if (!client) return;
          void client
            .preflight(provider, activeModelId || models[0]?.model_id || "local-model")
            .then(setPreflight)
            .catch((err) => setBannerError(err instanceof Error ? err.message : String(err)));
        }}
        onSaveSettings={async (patch: UpdateSettingsRequest) => {
          if (!client) return;
          const prevDefaultProvider = settingsRef.current?.default_provider;
          const updated = await client.updateSettings(patch);
          setSettings(updated);
          if (patch.terminal_mode && !activeSessionRef.current) {
            setDraftTerminalMode(updated.terminal_mode ?? patch.terminal_mode);
          }
          const defaultProviderChanged =
            Boolean(patch.default_provider) &&
            patch.default_provider !== prevDefaultProvider;
          const nextProv = defaultProviderChanged
            ? (patch.default_provider as ProviderType)
            : providerRef.current;
          if (defaultProviderChanged && patch.default_provider) {
            setProvider(patch.default_provider);
          }
          void refreshModels(client, nextProv, { syncSessionPlaceholder: true });
        }}
        onSaveProjectPrompts={async (patch) => {
          if (!client) return;
          const updated = await client.updateProjectPrompts({
            workspace_root:
              workspaceRoot && workspaceRoot !== "." ? workspaceRoot : undefined,
            ...patch,
          });
          setProjectPrompts(updated);
        }}
        onRevokeRule={async (ruleId) => {
          if (!client) return;
          await client.deletePermissionRule(ruleId);
          setRules((prev) => prev.filter((r) => r.id !== ruleId));
        }}
        onClose={() => {
          setSettingsOpen(false);
          setSettingsSection(null);
        }}
      />

      <SkillsModal
        open={skillsOpen}
        skills={skills}
        onSaveSkill={async (name, content, scope) => {
          if (!client) return;
          await client.saveSkill(name, content, scope, workspaceRoot);
          const refreshed = await client.listSkills(workspaceRoot);
          setSkills(refreshed);
        }}
        onClose={() => setSkillsOpen(false)}
      />
    </div>
  );
}
