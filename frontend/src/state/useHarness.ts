import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  type ApprovalScope,
  type ArchivesResponse,
  type Attachment,
  type GraphViewResponse,
  HarnassClient,
  type LoadedModelInfo,
  type ProjectPromptsResponse,
  type ProviderType,
  type RuntimeSettingsResponse,
  type ScratchListResponse,
  type SessionInfo,
  type SkillDocument,
  type SnapshotEntry,
  type SseEvent,
  type StoredPermissionRule,
  type TelemetryEventData,
  type TerminalMode,
  type UpdateSessionRequest,
  type UpdateSettingsRequest,
  type WorklogResponse,
  resolveBackendConnection,
} from "../api/client";
import { prepareFile } from "../features/composer/prepareFile";
import type { SendOptions } from "../features/composer/Composer";
import type { LiveStatus } from "../features/sidebar/SessionRow";
import { modelName } from "../utils/describe";
import { currentEffort, findMatchingModel, pickPreferredModel } from "../utils/models";
import { normalizeWorkspacePath, sameWorkspace } from "../utils/workspace";
import { type LiveTurn, applyTurnEvent } from "./liveTurn";
import {
  type AssistantEntry,
  type TimelineEntry,
  type UserEntry,
  buildTimeline,
  restingTelemetry,
} from "./timeline";

export type AppMode = "chat" | "code";
export type InspectorTab = "context" | "changes" | "archive" | "notes" | "map" | "terminal";

/** Choices for the next conversation, before it is saved as a session */
interface Drafts {
  effort: string;
  keepThinking: boolean;
  web: boolean;
  terminalMode: TerminalMode;
}

const PLACEHOLDER_MODEL = "local-model";
/** Remembers the open conversation while the window reloads, but not after a restart */
const OPEN_KEY = "harnass_open";
const saved = (key: string) => window.localStorage.getItem(`harnass_${key}`) ?? "";
const save = (key: string, value: string) => window.localStorage.setItem(`harnass_${key}`, value);
const message = (err: unknown) => (err instanceof Error ? err.message : String(err));
const modeOf = (s: SessionInfo): AppMode => (s.chat_only ? "chat" : "code");
const isProject = (path: string) => path !== "" && path !== ".";

/** Choose the model to use: the wanted one, unless it is unloaded and nobody insisted on it. */
function resolveModel(models: LoadedModelInfo[], wanted: string, insisted: boolean): string {
  const match =
    wanted && wanted !== PLACEHOLDER_MODEL ? findMatchingModel(models, wanted) : null;
  const loaded = pickPreferredModel(models.filter((m) => m.is_loaded));
  if (match && (match.is_loaded || insisted || !loaded)) return match.model_id;
  if (insisted && wanted && models.length === 0) return wanted;
  return loaded?.model_id ?? match?.model_id ?? models[0]?.model_id ?? wanted;
}

function thinkingMode(level: string): "think" | "fast" {
  return ["", "off", "none", "low", "minimal"].includes(level) ? "fast" : "think";
}

/** The state of the whole app and everything the user can do with it. */
export function useHarness() {
  const [client, setClient] = useState<HarnassClient | null>(null);
  const [bootError, setBootError] = useState<string | null>(null);
  const [mode, setMode] = useState<AppMode>(saved("mode") === "code" ? "code" : "chat");
  const [banner, setBanner] = useState<string | null>(null);

  const [settings, setSettings] = useState<RuntimeSettingsResponse | null>(null);
  const [skills, setSkills] = useState<SkillDocument[]>([]);
  const [rules, setRules] = useState<StoredPermissionRule[]>([]);
  const [projectPrompts, setProjectPrompts] = useState<ProjectPromptsResponse | null>(null);
  const [project, setProject] = useState(saved("workspace") || ".");
  const [projects, setProjects] = useState<string[]>([]);

  const [provider, setProvider] = useState<ProviderType>("llamacpp");
  const [models, setModels] = useState<LoadedModelInfo[]>([]);
  const [modelsError, setModelsError] = useState<string | null>(null);
  const [modelsChecked, setModelsChecked] = useState(false);
  const [activeModelId, setActiveModelId] = useState(saved("model"));
  const [loadingModelId, setLoadingModelId] = useState<string | null>(null);

  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [activeSession, setActiveSession] = useState<SessionInfo | null>(null);
  const [drafts, setDrafts] = useState<Drafts>({
    effort: "",
    keepThinking: false,
    web: false,
    terminalMode: "advanced",
  });

  const [timeline, setTimelineState] = useState<TimelineEntry[]>([]);
  const [live, setLive] = useState<LiveTurn | null>(null);
  const [liveStatus, setLiveStatus] = useState<Record<string, LiveStatus>>({});
  const [telemetry, setTelemetry] = useState<TelemetryEventData | null>(null);
  const [snapshots, setSnapshots] = useState<SnapshotEntry[]>([]);
  const [worklog, setWorklog] = useState<WorklogResponse | null>(null);
  const [graph, setGraph] = useState<GraphViewResponse | null>(null);
  const [archives, setArchives] = useState<ArchivesResponse | null>(null);
  const [scratch, setScratch] = useState<ScratchListResponse | null>(null);
  const [terminal, setTerminal] = useState<string[]>([]);

  // Everything above shows one conversation. Answers belong to the chat they were asked in,
  // so stream events only reach that state while their chat is the one on screen.
  const viewedId = useRef<string | null>(null);
  const liveTurns = useRef(new Map<string, LiveTurn>());
  const timelineRef = useRef<TimelineEntry[]>([]);
  const loading = useRef<Promise<void> | null>(null);
  const modelPicked = useRef(false);
  const lastOpen = useRef<Record<AppMode, string | null>>({ chat: null, code: null });
  const newConversationRef = useRef<() => void>(() => {});

  /** Current values for actions, so they can stay the same function between renders */
  const now = useRef({
    client, mode, project, provider, models, activeModelId, activeSession, sessions, settings, drafts,
  });
  now.current = {
    client, mode, project, provider, models, activeModelId, activeSession, sessions, settings, drafts,
  };

  const setTimeline = useCallback((next: TimelineEntry[]) => {
    timelineRef.current = next;
    setTimelineState(next);
  }, []);
  const addDivider = useCallback(
    (text: string) =>
      setTimeline([...timelineRef.current, { kind: "divider", id: `d_${Date.now()}`, text }]),
    [setTimeline],
  );
  /** Wrap a setter so a late response for a chat that is no longer open is dropped. */
  const ifViewed = useCallback(
    <T,>(id: string, apply: (value: T) => void) =>
      (value: T) => {
        if (viewedId.current === id) apply(value);
      },
    [],
  );
  const replaceSession = useCallback((next: SessionInfo) => {
    setSessions((prev) => prev.map((s) => (s.id === next.id ? next : s)));
    setActiveSession((prev) => (prev?.id === next.id ? next : prev));
  }, []);
  const refreshSessions = useCallback(async () => {
    const list = (await now.current.client?.listSessions()) ?? [];
    setSessions(list);
    return list;
  }, []);

  // ------------------------------------------------------------------ models

  const refreshModels = useCallback(async (): Promise<void> => {
    const { client: api, provider: source } = now.current;
    if (!api) return;
    let list: LoadedModelInfo[] = [];
    let problem: string | null = null;
    try {
      list = await api.listModels(source);
    } catch (err) {
      problem = message(err);
    }
    if (now.current.provider !== source) return;
    const id = resolveModel(list, now.current.activeModelId, modelPicked.current);
    // Callers go on with these right away, before the next render
    Object.assign(now.current, { models: list, activeModelId: id });
    setModels(list);
    setModelsChecked(true);
    setModelsError(problem);
    setActiveModelId(id);
  }, []);

  /** Change settings of the open conversation, or of the next one if none is open. */
  const updateSession = useCallback(
    async (patch: UpdateSessionRequest) => {
      const { client: api, activeSession: session } = now.current;
      setDrafts((d) => ({
        effort: patch.reasoning_level ?? d.effort,
        keepThinking: patch.preserve_thinking ?? d.keepThinking,
        // What a conversation may use stays with it and is not carried into the next one
        web: (session ? undefined : patch.web_enabled) ?? d.web,
        terminalMode: (session ? undefined : patch.terminal_mode) ?? d.terminalMode,
      }));
      if (!api || !session) return;
      try {
        replaceSession(await api.updateSession(session.id, patch));
      } catch (err) {
        ifViewed(session.id, setBanner)(message(err));
      }
    },
    [replaceSession, ifViewed],
  );

  const setEffort = useCallback(
    (level: string) =>
      updateSession({ reasoning_level: level, reasoning_mode: thinkingMode(level) }),
    [updateSession],
  );

  const selectModel = useCallback(
    (id: string) => {
      const before = now.current.activeModelId;
      modelPicked.current = true;
      setActiveModelId(id);
      save("model", id);
      if (id === before) return;
      void updateSession({ active_model_id: id });
      const entries = timelineRef.current;
      if (entries.length === 0 || liveTurns.current.has(viewedId.current ?? "")) return;
      const last = entries[entries.length - 1];
      const rest = last.id === "model_change" ? entries.slice(0, -1) : entries;
      setTimeline([
        ...rest,
        { kind: "divider", id: "model_change", text: `Model changed to ${modelName(id)}` },
      ]);
    },
    [setTimeline, updateSession],
  );

  const changeProvider = useCallback(
    async (next: ProviderType) => {
      modelPicked.current = false;
      now.current.provider = next;
      setProvider(next);
      setModels([]);
      await refreshModels();
      const id = now.current.activeModelId;
      await updateSession(id ? { provider: next, active_model_id: id } : { provider: next });
    },
    [refreshModels, updateSession],
  );

  /** Start a new chat with a model of the built-in engine. */
  const useBuiltIn = useCallback(
    async (id: string) => {
      newConversationRef.current();
      setMode("chat");
      save("mode", "chat");
      await changeProvider("llamacpp");
      selectModel(id);
    },
    [changeProvider, selectModel],
  );

  const loadModel = useCallback(
    async (id: string) => {
      const { client: api, provider: source } = now.current;
      if (!api) return;
      setLoadingModelId(id);
      try {
        const list = await api.loadModel(source, id, 24576);
        setModels(list);
        selectModel(findMatchingModel(list, id)?.model_id ?? id);
      } catch (err) {
        setBanner(message(err));
      } finally {
        setLoadingModelId(null);
      }
    },
    [selectModel],
  );

  // ------------------------------------------------------------------ opening conversations

  const clearView = useCallback(
    (id: string | null) => {
      viewedId.current = id;
      const turn = id ? (liveTurns.current.get(id) ?? null) : null;
      setLive(turn);
      setTimeline(turn?.timeline ?? []);
      setBanner(null);
      setTelemetry(null);
      setSnapshots([]);
      setWorklog(null);
      setGraph(null);
      setArchives(null);
      setScratch(null);
      setTerminal([]);
    },
    [setTimeline],
  );

  const newConversation = useCallback(
    (inProject?: string) => {
      clearView(null);
      setActiveSession(null);
      lastOpen.current[now.current.mode] = null;
      window.sessionStorage.removeItem(OPEN_KEY);
      setDrafts((d) => ({
        ...d,
        web: false,
        terminalMode: now.current.settings?.terminal_mode ?? "advanced",
      }));
      if (inProject) {
        setProject(inProject);
        save("workspace", inProject);
      }
    },
    [clearView],
  );

  newConversationRef.current = newConversation;

  const openSession = useCallback(
    async (session: SessionInfo) => {
      const { client: api, provider: before } = now.current;
      if (!api) return;
      const { id } = session;
      const kind = modeOf(session);
      clearView(id);
      setActiveSession(session);
      window.sessionStorage.setItem(OPEN_KEY, id);
      setMode(kind);
      save("mode", kind);
      lastOpen.current[kind] = id;
      if (kind === "code") {
        setProject(session.workspace_root);
        save("workspace", session.workspace_root);
      }
      setProvider(session.provider);
      const placeholder = session.active_model_id === PLACEHOLDER_MODEL;
      modelPicked.current = !placeholder;
      if (!placeholder) setActiveModelId(session.active_model_id);
      if (session.provider !== before) {
        now.current.provider = session.provider;
        setModels([]);
        void refreshModels();
      }

      const load = async () => {
        try {
          const wasLive = liveTurns.current.has(id);
          const [transcript, snaps, arch, files] = await Promise.all([
            api.getTranscript(id),
            api.listSnapshots(id),
            api.getArchives(id),
            api.listScratch(id),
          ]);
          if (viewedId.current !== id) return;
          if (!wasLive) setTimeline(buildTimeline(transcript.messages));
          setSnapshots(snaps);
          setArchives(arch);
          setScratch(files);
          const model = findMatchingModel(now.current.models, session.active_model_id);
          setTelemetry(
            (t) => t ?? restingTelemetry(session, now.current.settings?.soft_token_cap ?? 10_000, model),
          );
        } catch (err) {
          ifViewed(id, setBanner)(message(err));
        }
      };
      loading.current = load();
      await loading.current;
    },
    [clearView, ifViewed, refreshModels, setTimeline],
  );

  const changeMode = useCallback(
    (next: AppMode) => {
      if (next === now.current.mode) return;
      const back = now.current.sessions.find((s) => s.id === lastOpen.current[next]);
      setMode(next);
      save("mode", next);
      if (back) void openSession(back);
      else {
        clearView(null);
        setActiveSession(null);
      }
    },
    [clearView, openSession],
  );

  const loadProject = useCallback(async (path: string) => {
    const api = now.current.client;
    if (!api) return;
    const [list, prompts] = await Promise.all([
      api.listSkills(path),
      api.getProjectPrompts(path).catch(() => null),
    ]);
    setSkills(list);
    setProjectPrompts(prompts);
  }, []);

  useEffect(() => {
    if (client && isProject(project)) void loadProject(project).catch(() => {});
  }, [client, project, loadProject]);

  /** Add a folder as a project and start there. Throws, so a form can show what is wrong. */
  const openProject = useCallback(
    async (path: string) => {
      const api = now.current.client;
      if (!api) return;
      const known = await api.addWorkspace(normalizeWorkspacePath(path) || path.trim());
      setProjects(known.workspaces.map(normalizeWorkspacePath));
      setMode("code");
      save("mode", "code");
      newConversation(known.workspace_root);
    },
    [newConversation],
  );

  const deleteProject = useCallback(
    async (path: string) => {
      const api = now.current.client;
      if (!api) return;
      try {
        const known = await api.removeWorkspace(path, true);
        const left = known.workspaces.map(normalizeWorkspacePath);
        setProjects(left);
        await refreshSessions();
        if (sameWorkspace(path, now.current.project)) {
          newConversation(left[0] ?? normalizeWorkspacePath(known.workspace_root));
        }
      } catch (err) {
        setBanner(message(err));
      }
    },
    [newConversation, refreshSessions],
  );

  const deleteSession = useCallback(
    async (id: string) => {
      const api = now.current.client;
      if (!api) return;
      try {
        await api.deleteSession(id);
        await refreshSessions();
        if (viewedId.current === id) newConversation();
      } catch (err) {
        setBanner(message(err));
      }
    },
    [newConversation, refreshSessions],
  );

  // ------------------------------------------------------------------ asking and answering

  const createSession = useCallback(async (): Promise<SessionInfo> => {
    const s = now.current;
    if (!s.client) throw new Error("The backend is not connected yet.");
    const created = await s.client.createSession({
      title: "New Session",
      chat_only: s.mode === "chat",
      workspace_root: s.mode === "code" && isProject(s.project) ? s.project : undefined,
      provider: s.provider,
      active_model_id: s.activeModelId || PLACEHOLDER_MODEL,
      web_enabled: s.drafts.web,
      terminal_mode: s.drafts.terminalMode,
      reasoning_level: s.drafts.effort,
      reasoning_mode: thinkingMode(s.drafts.effort),
      preserve_thinking: s.drafts.keepThinking,
      rollover_mode: s.settings?.rollover_mode ?? "auto",
    });
    setSessions((prev) => [created, ...prev]);
    window.sessionStorage.setItem(OPEN_KEY, created.id);
    return created;
  }, []);

  /** The open conversation, saved first if it is new. */
  const ensureSession = useCallback(async (): Promise<SessionInfo> => {
    const open = now.current.activeSession;
    if (open) return open;
    const created = await createSession();
    viewedId.current = created.id;
    lastOpen.current[modeOf(created)] = created.id;
    setActiveSession(created);
    return created;
  }, [createSession]);

  const send = useCallback(
    async (text: string, opts: SendOptions & { attachments?: Attachment[] } = {}) => {
      const api = now.current.client;
      await loading.current; // the history must be on screen before a message is added below it
      if (!api || liveTurns.current.has(viewedId.current ?? "")) return;
      const existing = now.current.activeSession;
      const started = performance.now();
      const controller = new AbortController();
      const question: UserEntry = {
        kind: "user",
        id: `u_${Date.now()}`,
        text,
        attachments: opts.attachments ?? [],
        createdAt: new Date().toISOString(),
      };
      // A new conversation gets its real ID once the server has saved it
      let id = existing?.id ?? `new_${Date.now()}`;
      let turn: LiveTurn = {
        controller,
        timeline: [...timelineRef.current, question],
        answer: {
          kind: "assistant",
          id: `a_${Date.now()}`,
          parts: [],
          notices: [],
          createdAt: question.createdAt,
        },
        stage: "preparing",
        startedAt: started,
        stageStartedAt: started,
        step: 1,
        permissionPrompt: null,
      };

      const show = (next: LiveTurn) => {
        turn = next;
        liveTurns.current.set(id, next);
        const status: LiveStatus = next.permissionPrompt ? "approval" : "running";
        setLiveStatus((prev) => (prev[id] === status ? prev : { ...prev, [id]: status }));
        if (viewedId.current === id) {
          setLive(next);
          if (timelineRef.current !== next.timeline) setTimeline(next.timeline);
        }
      };
      const running = () => liveTurns.current.get(id)?.controller === controller;
      const finish = (end: Partial<AssistantEntry> = {}) => {
        if (!running()) return;
        turn = liveTurns.current.get(id) ?? turn;
        liveTurns.current.delete(id);
        setLiveStatus(({ [id]: _done, ...others }) => others);
        const answer = { ...turn.answer, ...end };
        answer.notices = [...turn.answer.notices, ...(end.notices ?? [])];
        const empty =
          !answer.parts.length && !answer.notices.length && !answer.error && !answer.cutOff && !answer.stopped;
        if (viewedId.current === id) {
          setLive(null);
          setTimeline(empty ? turn.timeline : [...turn.timeline, answer]);
        }
      };

      const onEvent = (ev: SseEvent) => {
        if (!running()) return;
        show(applyTurnEvent(liveTurns.current.get(id) ?? turn, ev, performance.now()));
        const drop = () => {};
        switch (ev.type) {
          case "status": {
            const { title } = ev.data;
            if (!title) break;
            const rename = (s: SessionInfo) => (s.id === id ? { ...s, title } : s);
            setSessions((prev) => prev.map(rename));
            setActiveSession((prev) => prev && rename(prev));
            break;
          }
          case "tool_result":
            if (ev.data.ok && ev.data.output.includes("snapshot=step_")) {
              void api.listSnapshots(id).then(ifViewed(id, setSnapshots)).catch(drop);
            }
            break;
          case "terminal_delta":
            ifViewed<string>(id, (out) => setTerminal((prev) => [...prev, out]))(ev.data.delta);
            break;
          case "rollover":
            if (ev.data.triggered) {
              void api.getArchives(id).then(ifViewed(id, setArchives)).catch(drop);
            }
            break;
          case "worklog_appended":
            void api.getWorklog(id).then(ifViewed(id, setWorklog)).catch(drop);
            break;
          case "telemetry":
            ifViewed(id, setTelemetry)(ev.data);
            break;
          case "done":
            finish({ cutOff: ev.data.cut_off, stopped: ev.data.message });
            void refreshSessions()
              .then((list) => {
                const fresh = list.find((s) => s.id === id);
                if (fresh) setActiveSession((prev) => (prev?.id === id ? fresh : prev));
              })
              .catch(drop);
            break;
          case "aborted":
            finish({ notices: ["Stopped"] });
            break;
          case "error":
            finish({ error: ev.data.message || "The model server stopped unexpectedly." });
            break;
        }
      };

      if (!existing) viewedId.current = id;
      setBanner(null);
      show(turn);
      try {
        const stopIfAborted = () => controller.signal.throwIfAborted();
        let session = existing;
        if (!session) {
          session = await createSession();
          const wasViewed = viewedId.current === id;
          liveTurns.current.delete(id);
          setLiveStatus(({ [id]: _temporary, ...others }) => others);
          id = session.id;
          if (wasViewed) {
            viewedId.current = id;
            lastOpen.current[modeOf(session)] = id;
            setActiveSession(session);
          }
          show(turn);
          stopIfAborted();
        }
        if (now.current.models.length === 0) await refreshModels();
        const wanted = now.current.activeModelId;
        if (wanted && wanted !== session.active_model_id && viewedId.current === id) {
          session = await api.updateSession(id, { active_model_id: wanted });
          replaceSession(session);
        }
        const uploaded: Attachment[] = [];
        for (const file of opts.files ?? []) {
          stopIfAborted();
          uploaded.push(await api.addAttachment(id, await prepareFile(file)));
        }
        if (uploaded.length > 0) {
          const attachments = [...question.attachments, ...uploaded];
          const timelineNow = turn.timeline.map((e) => (e.id === question.id ? { ...question, attachments } : e));
          question.attachments = attachments;
          show({ ...turn, timeline: timelineNow });
        }
        stopIfAborted();
        const model = findMatchingModel(now.current.models, session.active_model_id);
        await api.streamChat(
          id,
          {
            message: text,
            attachments: question.attachments.map((a) => a.id),
            plan_mode: opts.planMode ?? false,
            skill: opts.skill,
            engine_context_length: model?.context_length ?? undefined,
          },
          onEvent,
          controller.signal,
        );
        // Does nothing when the stream ended properly, with a done, aborted or error event
        finish({ error: "The connection closed before the answer was finished." });
      } catch (err) {
        finish(controller.signal.aborted ? { notices: ["Stopped"] } : { error: message(err) });
      }
    },
    [createSession, ifViewed, refreshModels, refreshSessions, replaceSession, setTimeline],
  );

  const stop = useCallback(async () => {
    const id = viewedId.current;
    const turn = id ? liveTurns.current.get(id) : undefined;
    if (!id || !turn) return;
    turn.controller.abort();
    // The server also notices the closed connection; this only makes it faster
    await now.current.client?.abortSession(id).catch(() => {});
  }, []);

  /** Send an earlier message again. It and everything after it is replaced. */
  const resend = useCallback(
    async (entry: UserEntry, text: string) => {
      const { client: api, activeSession: session } = now.current;
      if (!api || !session || entry.messageId === undefined) return;
      if (liveTurns.current.has(session.id)) return;
      try {
        await api.rewind(session.id, entry.messageId);
      } catch (err) {
        setBanner(message(err));
        return;
      }
      const at = timelineRef.current.findIndex((e) => e.id === entry.id);
      setTimeline(timelineRef.current.slice(0, Math.max(0, at)));
      await send(text, { attachments: entry.attachments });
    },
    [send, setTimeline],
  );

  const resolvePermission = useCallback(async (scope: ApprovalScope, note?: string) => {
    const id = viewedId.current;
    const prompt = id ? liveTurns.current.get(id)?.permissionPrompt : null;
    const api = now.current.client;
    if (!api || !id || !prompt) return;
    try {
      await api.resolvePermission(id, prompt.request_id, scope, note);
      // The answer may already have moved on to its next request, which must stay open
      const turn = liveTurns.current.get(id);
      if (turn?.permissionPrompt?.request_id === prompt.request_id) {
        const next: LiveTurn = {
          ...turn,
          permissionPrompt: null,
          stage: "working",
          stageStartedAt: performance.now(),
        };
        liveTurns.current.set(id, next);
        setLiveStatus((prev) => ({ ...prev, [id]: "running" }));
        if (viewedId.current === id) setLive(next);
      }
      if (scope === "always") await refreshRules();
    } catch (err) {
      setBanner(message(err));
    }
  }, []);

  const undoEdit = useCallback(
    async (stepId: number) => {
      const { client: api, activeSession: session } = now.current;
      if (!api || !session) return;
      try {
        const done = await api.restoreSnapshot(session.id, stepId);
        if (viewedId.current !== session.id) return;
        addDivider(`Put back ${done.target_path.split("/").pop()} as it was before the edit`);
        setSnapshots(await api.listSnapshots(session.id));
      } catch (err) {
        setBanner(message(err));
      }
    },
    [addDivider],
  );

  /** Archive older messages: all of a finished task, or just the oldest ones. */
  const archive = useCallback(
    async (kind: "checkpoint" | "compress", note = "") => {
      const { client: api, activeSession: session } = now.current;
      if (!api || !session || liveTurns.current.has(session.id)) return;
      try {
        const done =
          kind === "checkpoint" ? await api.checkpoint(session.id, note) : await api.compress(session.id);
        if (viewedId.current !== session.id) return;
        addDivider(
          done.triggered === false
            ? "Nothing to archive yet"
            : `Older messages archived: ${done.before_tokens} to ${done.after_tokens} tokens`,
        );
        setTelemetry((t) => t && { ...t, hot_tokens_estimate: done.after_tokens ?? 0 });
        setArchives(await api.getArchives(session.id));
      } catch (err) {
        ifViewed(session.id, setBanner)(message(err));
      }
    },
    [addDivider, ifViewed],
  );

  const refreshInspector = useCallback(
    async (tab: InspectorTab, rebuild = false) => {
      const { client: api, activeSession: session } = now.current;
      if (!api || !session) return;
      const { id } = session;
      try {
        if (tab === "changes") ifViewed(id, setSnapshots)(await api.listSnapshots(id));
        if (tab === "notes") ifViewed(id, setWorklog)(await api.getWorklog(id));
        if (tab === "map") {
          if (rebuild) await api.refreshGraph(id);
          ifViewed(id, setGraph)(await api.getGraph(id));
        }
        if (tab === "archive") {
          ifViewed(id, setArchives)(await api.getArchives(id));
          ifViewed(id, setScratch)(await api.listScratch(id));
        }
      } catch (err) {
        ifViewed(id, setBanner)(message(err));
      }
    },
    [ifViewed],
  );

  const runInTerminal = useCallback(
    async (command: string) => {
      try {
        const session = await ensureSession();
        const add = ifViewed<string>(session.id, (line) => setTerminal((prev) => [...prev, line]));
        add(`\r\n$ ${command}\r\n`);
        const done = await now.current.client?.execTerminal(session.id, command);
        if (done) add(done.output || (done.ok ? "" : `${done.error ?? "The command failed."}\r\n`));
      } catch (err) {
        setBanner(message(err));
      }
    },
    [ensureSession, ifViewed],
  );

  // ------------------------------------------------------------------ settings

  const saveSettings = useCallback(
    async (patch: UpdateSettingsRequest) => {
      const { client: api, settings: before } = now.current;
      if (!api) return;
      const next = await api.updateSettings(patch);
      setSettings(next);
      if (patch.terminal_mode && !now.current.activeSession) {
        setDrafts((d) => ({ ...d, terminalMode: next.terminal_mode }));
      }
      if (patch.default_provider && patch.default_provider !== before?.default_provider) {
        await changeProvider(patch.default_provider);
      } else {
        void refreshModels();
      }
    },
    [changeProvider, refreshModels],
  );

  /** Run this chat and new ones on the app's own engine instead of another program. */
  const useOwnEngine = useCallback(async () => {
    if (now.current.settings?.default_provider === "llamacpp") await changeProvider("llamacpp");
    else await saveSettings({ default_provider: "llamacpp" });
  }, [changeProvider, saveSettings]);

  const savePrompts = useCallback(async (patch: { project_rules: string; project_brief: string }) => {
    const { client: api, project: path } = now.current;
    if (!api) return;
    setProjectPrompts(
      await api.updateProjectPrompts({ workspace_root: isProject(path) ? path : undefined, ...patch }),
    );
  }, []);

  const refreshSkills = useCallback(async () => {
    const { client: api, project: path } = now.current;
    if (api) setSkills(await api.listSkills(isProject(path) ? path : undefined));
  }, []);
  /** The skill a message would get if it was sent now */
  const findSkill = useCallback(async (text: string, signal: AbortSignal) => {
    const { client: api, activeSession: session, mode: where, drafts: next, project: path } = now.current;
    const found = await api?.trySkills(
      text,
      {
        sessionId: session?.id,
        chatOnly: where === "chat",
        web: next.web,
        workspaceRoot: isProject(path) ? path : undefined,
      },
      signal,
    );
    return found?.matches.find((m) => m.name === found.chosen) ?? null;
  }, []);

  const refreshRules = useCallback(async () => {
    const api = now.current.client;
    if (api) setRules(await api.listPermissionRules());
  }, []);
  const revokeRule = useCallback(async (id: number) => {
    await now.current.client?.deletePermissionRule(id);
    setRules((prev) => prev.filter((r) => r.id !== id));
  }, []);

  const searchChats = useCallback(
    async (query: string) => (await now.current.client?.searchChats(query)) ?? [],
    [],
  );
  const findFiles = useCallback(async (query: string) => {
    const { client: api, project: path } = now.current;
    return (await api?.listWorkspaceFiles(isProject(path) ? path : undefined, query))?.files ?? [];
  }, []);
  const loadAttachment = useCallback(async (item: Attachment): Promise<Blob> => {
    const { client: api, activeSession: session } = now.current;
    if (!api || !session) throw new Error("No chat is open.");
    return api.readAttachment(session.id, item.id);
  }, []);

  // ------------------------------------------------------------------ start

  useEffect(() => {
    let cancelled = false;
    async function boot() {
      const api = new HarnassClient(await resolveBackendConnection());
      await api.health();
      const [loaded, savedRules, list, known] = await Promise.all([
        api.getSettings(),
        api.listPermissionRules(),
        api.listSessions(),
        api.listWorkspaces(),
      ]);
      if (cancelled) return;
      setClient(api);
      now.current.client = api;
      setSettings(loaded);
      now.current.settings = loaded;
      setRules(savedRules);
      setSessions(list);
      setProjects(known.workspaces.map(normalizeWorkspacePath));
      setDrafts((d) => ({ ...d, terminalMode: loaded.terminal_mode }));

      const start: AppMode = (saved("mode") as AppMode) || (list[0] ? modeOf(list[0]) : "chat");
      setMode(start);
      now.current.mode = start;
      const last = saved("workspace");
      setProject(
        known.workspaces.find((w) => sameWorkspace(w, last)) ?? normalizeWorkspacePath(known.workspace_root),
      );
      // A reload stays where it was. After a restart, Code picks up the last session, while
      // Chat starts empty: adding to an old chat would make the model read all of it again.
      const open = window.sessionStorage.getItem(OPEN_KEY);
      const back =
        list.find((s) => s.id === open) ??
        (start === "code" ? list.find((s) => modeOf(s) === "code") : undefined);
      const source = back?.provider ?? loaded.default_provider;
      setProvider(source);
      now.current.provider = source;
      if (back) await openSession(back);
      await refreshModels();
    }
    boot().catch((err) => {
      if (!cancelled) setBootError(message(err));
    });
    return () => {
      cancelled = true;
    };
  }, [openSession, refreshModels]);

  // Notice when the model server starts or loads another model
  useEffect(() => {
    if (!client) return;
    const sync = () => {
      if (liveTurns.current.size === 0 && document.visibilityState !== "hidden") void refreshModels();
    };
    const timer = window.setInterval(sync, 15_000);
    window.addEventListener("focus", sync);
    document.addEventListener("visibilitychange", sync);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", sync);
      document.removeEventListener("visibilitychange", sync);
    };
  }, [client, refreshModels]);

  const model = useMemo(() => findMatchingModel(models, activeModelId), [models, activeModelId]);
  const effort = useMemo(() => {
    const levels = model?.reasoning_levels ?? [];
    if (!model || levels.length < 2) return null;
    return {
      levels,
      standard: model.default_reasoning_level ?? "",
      current: currentEffort(
        model,
        activeSession?.reasoning_level ?? drafts.effort,
        activeSession?.reasoning_mode ?? "fast",
      ),
    };
  }, [model, activeSession, drafts.effort]);

  /** What the project says about itself, if new sessions start with it */
  const notes = useMemo(() => {
    if (!projectPrompts?.notes_file || settings?.ignored_notes?.includes(projectPrompts.workspace_root)) return null;
    return { file: projectPrompts.notes_file, tokens: projectPrompts.notes_tokens ?? 0 };
  }, [projectPrompts, settings]);

  return {
    bootError, connected: client !== null, client, mode, banner, setBanner,
    settings, skills, rules, project, projects, projectPrompts, notes,
    provider, models, modelsError, modelsChecked, activeModelId, model, effort, loadingModelId,
    sessions, activeSession, timeline, live, liveStatus,
    web: activeSession?.web_enabled ?? drafts.web,
    keepThinking: activeSession?.preserve_thinking ?? drafts.keepThinking,
    terminalMode: activeSession?.terminal_mode ?? drafts.terminalMode,
    telemetry, snapshots, worklog, graph, archives, scratch, terminal,
    changeMode, newConversation, openSession, deleteSession, openProject, deleteProject,
    send, stop, resend, resolvePermission, undoEdit, archive,
    updateSession, selectModel, setEffort, changeProvider, loadModel, refreshModels,
    useBuiltIn, useOwnEngine,
    refreshInspector, runInTerminal, saveSettings, savePrompts, refreshSkills, findSkill, revokeRule, refreshRules,
    searchChats, findFiles, loadAttachment,
  };
}

export type Harness = ReturnType<typeof useHarness>;
