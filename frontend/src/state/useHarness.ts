import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  type ApprovalScope,
  type ArchivesResponse,
  type Attachment,
  type ChatCommandResponse,
  type CloudUse,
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
import { modelName } from "../utils/describe";
import { chatLimit, contextOf, currentEffort, findMatchingModel, ownLimit, pickPreferredModel } from "../utils/models";
import { normalizeWorkspacePath, sameWorkspace } from "../utils/workspace";
import { applyTurnEvent, newTurn } from "./liveTurn";
import {
  type AssistantEntry, type TimelineEntry, type UserEntry, buildTimeline, newQuestion, restingTelemetry,
} from "./timeline";
import { useAgentsRun } from "./useAgentsRun";
import { useJob } from "./useJob";
import { useResearch } from "./useResearch";
import { type RunTurn, useTurns } from "./useTurns";

export type AppMode = "chat" | "research" | "code";
export type InspectorTab =
  | "tasks"
  | "context"
  | "usage"
  | "changes"
  | "git"
  | "servers"
  | "browser"
  | "archive"
  | "notes"
  | "map"
  | "terminal";

/** Choices for the next conversation, before it is saved as a session */
interface Drafts {
  effort: string;
  keepThinking: boolean;
  web: boolean;
  shell: boolean;
  terminalMode: TerminalMode;
}

const PLACEHOLDER_MODEL = "local-model";
/** Remembers the open conversation while the window reloads, but not after a restart */
const OPEN_KEY = "harnass_open";
const saved = (key: string) => window.localStorage.getItem(`harnass_${key}`) ?? "";
const save = (key: string, value: string) => window.localStorage.setItem(`harnass_${key}`, value);
const message = (err: unknown) => (err instanceof Error ? err.message : String(err));
const modeOf = (s: SessionInfo): AppMode => (s.research ? "research" : s.chat_only ? "chat" : "code");
const isProject = (path: string) => path !== "" && path !== ".";

/** Choose the model to use: the wanted one, unless it is unloaded and nobody insisted on it. */
function resolveModel(models: LoadedModelInfo[], wanted: string, insisted: boolean): string {
  const match =
    wanted && wanted !== PLACEHOLDER_MODEL ? findMatchingModel(models, wanted) : null;
  const loaded = pickPreferredModel(models.filter((m) => m.is_loaded));
  if (match && (match.is_loaded || insisted || !loaded)) return match.model_id;
  if (insisted && wanted && (models.length === 0 || wanted.startsWith("cloud/"))) return wanted;
  return loaded?.model_id ?? match?.model_id ?? models[0]?.model_id ?? wanted;
}

function thinkingMode(level: string): "think" | "fast" {
  return ["", "off", "none", "low", "minimal", "auto"].includes(level) ? "fast" : "think";
}

/** The state of the whole app and everything the user can do with it. */
export function useHarness() {
  const [client, setClient] = useState<HarnassClient | null>(null);
  const [bootError, setBootError] = useState<string | null>(null);
  const [mode, setMode] = useState<AppMode>((saved("mode") as AppMode) || "chat");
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
    shell: false,
    terminalMode: "advanced",
  });

  // Everything from here on shows one conversation, the one that is open
  const {
    timeline, live, liveStatus, viewedId, liveTurns, timelineRef,
    setTimeline, addDivider, ifViewed, viewChat, showTurn, dropTurn, endTurn,
  } = useTurns();
  const [telemetry, setTelemetry] = useState<TelemetryEventData | null>(null);
  const [spending, setSpending] = useState<CloudUse | null>(null);
  const [snapshots, setSnapshots] = useState<SnapshotEntry[]>([]);
  const [worklog, setWorklog] = useState<WorklogResponse | null>(null);
  const [graph, setGraph] = useState<GraphViewResponse | null>(null);
  const [archives, setArchives] = useState<ArchivesResponse | null>(null);
  const [scratch, setScratch] = useState<ScratchListResponse | null>(null);
  const [terminal, setTerminal] = useState<string[]>([]);

  const loading = useRef<Promise<void> | null>(null);
  const modelPicked = useRef(false);
  const lastOpen = useRef<Record<AppMode, string | null>>({ chat: null, research: null, code: null });
  const newConversationRef = useRef<() => void>(() => {});

  /** Current values for actions, so they can stay the same function between renders */
  const now = useRef({
    client, mode, project, provider, models, activeModelId, activeSession, sessions, settings, drafts,
  });
  now.current = {
    client, mode, project, provider, models, activeModelId, activeSession, sessions, settings, drafts,
  };

  /** Open a conversation, or none. Who goes on right away, before the next render, must not get the one before. */
  const showSession = useCallback((session: SessionInfo | null) => {
    now.current.activeSession = session;
    setActiveSession(session);
  }, []);
  const replaceSession = useCallback((next: SessionInfo) => {
    if (now.current.activeSession?.id === next.id) now.current.activeSession = next;
    setSessions((prev) => prev.map((s) => (s.id === next.id ? next : s)));
    setActiveSession((prev) => (prev?.id === next.id ? next : prev));
  }, []);
  const refreshSessions = useCallback(async () => {
    const list = (await now.current.client?.listSessions()) ?? [];
    setSessions(list);
    return list;
  }, []);

  // ------------------------------------------------------------------ models

  /** Take a model. A list that arrives before the next render must not bring back the one before. */
  const showModel = useCallback((id: string) => {
    now.current.activeModelId = id;
    setActiveModelId(id);
  }, []);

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
    async (patch: UpdateSessionRequest, of: SessionInfo | null = now.current.activeSession) => {
      const { client: api } = now.current;
      const session = of;
      setDrafts((d) => ({
        effort: patch.reasoning_level ?? d.effort,
        keepThinking: patch.preserve_thinking ?? d.keepThinking,
        // What a conversation may use stays with it and is not carried into the next one
        web: (session ? undefined : patch.web_enabled) ?? d.web,
        shell: (session ? undefined : patch.shell_enabled) ?? d.shell,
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
      showModel(id);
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
    [setTimeline, showModel, updateSession],
  );

  const changeProvider = useCallback(
    async (next: ProviderType) => {
      const session = now.current.activeSession;
      modelPicked.current = false;
      now.current.provider = next;
      setProvider(next);
      setModels([]);
      await refreshModels();
      if (now.current.provider !== next) return; // a chat with another source was opened meanwhile
      const id = now.current.activeModelId;
      await updateSession(id ? { provider: next, active_model_id: id } : { provider: next }, session);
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
      const { client: api, provider: source, activeSession: session } = now.current;
      const asked = viewedId.current;
      if (!api) return;
      setLoadingModelId(id);
      try {
        const list = await api.loadModel(source, id, 24576);
        if (now.current.provider === source) setModels(list);
        const loaded = findMatchingModel(list, id)?.model_id ?? id;
        // It takes minutes, and another chat can be open by then, which keeps its own model
        if (viewedId.current === asked) selectModel(loaded);
        else if (session) replaceSession(await api.updateSession(session.id, { active_model_id: loaded }));
      } catch (err) {
        setBanner(message(err));
      } finally {
        setLoadingModelId(null);
      }
    },
    [replaceSession, selectModel],
  );

  // ------------------------------------------------------------------ opening conversations

  const clearView = useCallback(
    (id: string | null) => {
      viewChat(id);
      setBanner(null);
      setTelemetry(null);
      setSnapshots([]);
      setWorklog(null);
      setGraph(null);
      setArchives(null);
      setScratch(null);
      setTerminal([]);
    },
    [viewChat],
  );

  const newConversation = useCallback(
    (inProject?: string) => {
      clearView(null);
      showSession(null);
      lastOpen.current[now.current.mode] = null;
      window.sessionStorage.removeItem(OPEN_KEY);
      setDrafts((d) => ({
        ...d,
        web: false,
        shell: false,
        terminalMode: now.current.settings?.terminal_mode ?? "advanced",
      }));
      if (inProject) {
        setProject(inProject);
        save("workspace", inProject);
      }
    },
    [clearView, showSession],
  );

  newConversationRef.current = newConversation;

  const openSession = useCallback(
    async (session: SessionInfo) => {
      const { client: api, provider: before } = now.current;
      if (!api) return;
      const { id } = session;
      const kind = modeOf(session);
      clearView(id);
      showSession(session);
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
      if (!placeholder) showModel(session.active_model_id);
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
            (t) => t ?? restingTelemetry(session, ownLimit(now.current.settings, model), model),
          );
        } catch (err) {
          ifViewed(id, setBanner)(message(err));
        }
      };
      loading.current = load();
      await loading.current;
    },
    [clearView, ifViewed, refreshModels, setTimeline, showModel, showSession],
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
        showSession(null);
      }
    },
    [clearView, openSession, showSession],
  );

  const loadProject = useCallback(async (path: string) => {
    const api = now.current.client;
    if (!api) return;
    setProjectPrompts(null); // until they are here, nobody may change those of the project before
    const [list, prompts] = await Promise.all([
      api.listSkills(path).catch(() => null),
      api.getProjectPrompts(path).catch(() => null),
    ]);
    if (now.current.project !== path) return; // meanwhile another project was opened
    if (list) setSkills(list);
    setProjectPrompts(prompts);
  }, []);

  useEffect(() => {
    if (client && isProject(project)) void loadProject(project);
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
        for (const s of now.current.sessions) {
          if (sameWorkspace(s.workspace_root, path)) {
            liveTurns.current.get(s.id)?.controller.abort();
            dropTurn(s.id);
          }
        }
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
    [dropTurn, newConversation, refreshSessions],
  );

  /** Give a conversation another name, or pin it. It does not have to be the open one. */
  const labelSession = useCallback(
    async (id: string, patch: Pick<UpdateSessionRequest, "title" | "pinned">) => {
      try {
        replaceSession(await now.current.client!.updateSession(id, patch));
      } catch (err) {
        setBanner(message(err));
      }
    },
    [replaceSession],
  );

  const deleteSession = useCallback(
    async (id: string) => {
      const api = now.current.client;
      if (!api) return;
      try {
        liveTurns.current.get(id)?.controller.abort();
        dropTurn(id);
        await api.deleteSession(id);
        await refreshSessions();
        if (viewedId.current === id) newConversation();
      } catch (err) {
        setBanner(message(err));
      }
    },
    [dropTurn, newConversation, refreshSessions],
  );

  // ------------------------------------------------------------------ asking and answering

  const createSession = useCallback(async (): Promise<SessionInfo> => {
    const s = now.current;
    if (!s.client) throw new Error("The backend is not connected yet.");
    const created = await s.client.createSession({
      title: "New Session",
      chat_only: s.mode !== "code",
      research: s.mode === "research",
      workspace_root: s.mode === "code" && isProject(s.project) ? s.project : undefined,
      provider: s.provider,
      active_model_id: s.activeModelId || PLACEHOLDER_MODEL,
      web_enabled: s.drafts.web,
      shell_enabled: s.drafts.shell,
      terminal_mode: s.drafts.terminalMode,
      reasoning_level: s.drafts.effort,
      reasoning_mode: thinkingMode(s.drafts.effort),
      preserve_thinking: s.drafts.keepThinking,
      rollover_mode: s.settings?.rollover_mode ?? "auto",
      auto_rollover_strategy: s.settings?.auto_rollover_strategy ?? "archive",
      space_id: "",
      data_analysis_enabled: false,
      isolate_worktree: false,
    });
    // A list that was asked for at the same moment can hold it already
    setSessions((prev) => [created, ...prev.filter((s) => s.id !== created.id)]);
    window.sessionStorage.setItem(OPEN_KEY, created.id);
    return created;
  }, []);

  /** The open conversation, saved first if it is new. */
  const ensureSession = useCallback(async (): Promise<SessionInfo> => {
    const open = now.current.activeSession;
    if (open) return open;
    const viewed = viewedId.current;
    const created = await createSession();
    if (viewedId.current !== viewed) return created; // another chat was opened meanwhile
    viewedId.current = created.id;
    lastOpen.current[modeOf(created)] = created.id;
    showSession(created);
    return created;
  }, [createSession, showSession]);

  /**
   * Show a stream of the server in the open conversation, which is saved first if it is new.
   * `ask` starts the stream. The answer goes on while another conversation is open.
   */
  const runTurn: RunTurn = useCallback(
    async (question, ask, into) => {
      const api = now.current.client;
      let existing = into ?? now.current.activeSession;
      // The history must be on screen before a message is added below it
      if (existing && viewedId.current === existing.id) await loading.current;
      if (!api) return "The backend is not connected yet.";
      if (liveTurns.current.has(existing?.id ?? viewedId.current ?? "")) return "This chat is still answering.";
      existing = now.current.sessions.find((s) => s.id === existing?.id) ?? existing;
      const controller = new AbortController();
      // A new conversation gets its real ID once the server has saved it
      let id = existing?.id ?? `new_${Date.now()}`;
      const current = () => {
        const turn = liveTurns.current.get(id);
        return turn?.controller === controller ? turn : undefined;
      };
      const finish = (end: Partial<AssistantEntry> = {}) => {
        if (current()) endTurn(id, end);
      };

      /** Whether the server has the question. It says something as soon as it does */
      let arrived = false;
      /** A research names its session while it works, and no event says so */
      let named = false;
      const onEvent = (ev: SseEvent) => {
        arrived = true;
        const turn = current();
        if (!turn) return;
        const batch =
          ev.type === "content_delta" ||
          ev.type === "thinking_delta" ||
          ev.type === "prompt_progress";
        showTurn(id, applyTurnEvent(turn, ev, performance.now()), batch);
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
          case "research":
            if (named || ev.data.parts.length === 0) break;
            named = true;
            void refreshSessions()
              .then((list) => {
                const fresh = list.find((s) => s.id === id);
                if (fresh) setActiveSession((prev) => (prev?.id === id ? fresh : prev));
              })
              .catch(drop);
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
            finish(
              turn.job
                ? {}
                : {
                    cutOff: ev.data.cut_off,
                    stopped: ev.data.message,
                    grounding: ev.data.grounding,
                  },
            );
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
            finish({
              error: ev.data.message || "The model server stopped unexpectedly.",
              ...(ev.data.context_full && { gotLong: true }),
            });
            break;
        }
      };

      if (!existing) viewedId.current = id;
      setBanner(null);
      let before = timelineRef.current;
      if (existing && viewedId.current !== existing.id) {
        // Meanwhile another chat was opened. The question stays with the one it was written in
        const kept = await api.getTranscript(existing.id).catch(() => null);
        before = buildTimeline(kept?.messages ?? []);
      }
      before = before.filter((entry) => !("unsent" in entry && entry.unsent));
      showTurn(id, newTurn(controller, question ? [...before, question] : before, performance.now()));
      const lost = (why: string) => {
        const turn = current();
        if (arrived || !question || !turn) return null;
        const mark = (e: TimelineEntry) => (e.id === question.id ? { ...e, unsent: true } : e);
        liveTurns.current.set(id, { ...turn, timeline: turn.timeline.map(mark) });
        if (viewedId.current !== id) setBanner(`A message to “${existing?.title ?? "a new chat"}” was not sent: ${why}`);
        return why;
      };
      try {
        const { signal } = controller;
        let session = existing;
        if (!session) {
          session = await createSession();
          const wasViewed = viewedId.current === id;
          const turn = current();
          dropTurn(id);
          id = session.id;
          if (wasViewed) {
            viewedId.current = id;
            lastOpen.current[modeOf(session)] = id;
            showSession(session);
          }
          if (turn) showTurn(id, turn);
          signal.throwIfAborted();
        }
        if (now.current.models.length === 0) await refreshModels();
        const wanted = now.current.activeModelId;
        if (wanted && wanted !== session.active_model_id && viewedId.current === id) {
          session = await api.updateSession(id, { active_model_id: wanted });
          replaceSession(session);
        }
        signal.throwIfAborted();
        await ask({
          api,
          session,
          contextLength:
            findMatchingModel(now.current.models, session.active_model_id)?.context_length ?? undefined,
          signal,
          onEvent,
          changeQuestion: (next) => {
            const turn = current();
            if (!turn) return;
            showTurn(id, { ...turn, timeline: turn.timeline.map((e) => (e.id === next.id ? next : e)) });
          },
        });
        // Both do nothing when the stream ended properly, with a done, aborted or error event
        const why = lost("The connection closed before the answer was finished.");
        finish({ error: "The connection closed before the answer was finished.", ...(why && { unsent: true }) });
        return why;
      } catch (err) {
        const why = lost(message(err));
        finish({
          ...(controller.signal.aborted ? { notices: ["Stopped"] } : { error: message(err) }),
          ...(why && { unsent: true }),
        });
        return why;
      }
    },
    [createSession, dropTurn, endTurn, ifViewed, refreshModels, refreshSessions, replaceSession, showSession, showTurn],
  );

  const send = useCallback(
    (text: string, opts: SendOptions & { attachments?: Attachment[]; into?: SessionInfo } = {}) => {
      const question = newQuestion(text, opts.attachments);
      return runTurn(question, async ({ api, session, contextLength, signal, onEvent, changeQuestion }) => {
        const attachments = [...question.attachments];
        for (const [i, file] of (opts.files ?? []).entries()) {
          signal.throwIfAborted();
          attachments.push(await api.addAttachment(session.id, await prepareFile(file), opts.uses?.[i]));
        }
        if (opts.files?.length) changeQuestion({ ...question, attachments });
        signal.throwIfAborted();
        await api.streamChat(
          session.id,
          {
            message: text,
            attachments: attachments.map((a) => a.id),
            plan_mode: opts.planMode ?? false,
            skill: opts.skill,
            verification_level: opts.checks,
            engine_context_length: contextLength,
          },
          onEvent,
          signal,
        );
      }, opts.into);
    },
    [runTurn],
  );

  const report = useCallback((id: string, err: unknown) => ifViewed(id, setBanner)(message(err)), [ifViewed]);
  const job = useJob({
    now, sessionId: activeSession?.chat_only ? null : (activeSession?.id ?? null), live: live !== null, runTurn, report,
  });

  const { load: loadJob, loadNewest: loadJobs } = job;

  const reloadChat = useCallback(
    async (id: string) => {
      const transcript = await now.current.client?.getTranscript(id);
      if (transcript && viewedId.current === id && !liveTurns.current.has(id)) {
        setTimeline(buildTimeline(transcript.messages));
      }
    },
    [setTimeline],
  );
  const research = useResearch({
    now, sessionId: activeSession?.research ? activeSession.id : null, live: live !== null, runTurn, report,
    reloadChat,
  });
  const { loadNewest: loadResearches } = research;
  // What came of the agents is a message of the chat, and the tasks they have done are ticked in its job
  useAgentsRun(client, activeSession && !activeSession.chat_only ? activeSession.id : null, (id) => {
    void reloadChat(id).catch((err) => report(id, err));
    void loadJob(id);
    if (now.current.provider === "openai_compat") void client?.cloudUse(id).then(ifViewed(id, setSpending), () => {});
  });

  /** Try small mistakes in the code that this chat has changed, to see whether its tests notice them. */
  const trySmallMistakes = useCallback(
    () => runTurn(null, ({ api, session, signal, onEvent }) => api.trySmallMistakes(session.id, onEvent, signal)),
    [runTurn],
  );

  const stop = useCallback(async () => {
    const id = viewedId.current;
    if (!id) return;
    const turn = liveTurns.current.get(id);
    const abort = async () => (await now.current.client?.abortSession(id).catch(() => null))?.aborted;
    // A job says how far it came until it is paused. Without a turn, another window runs it
    if ((!turn || turn.job || turn.research || turn.shortens || turn.mistakes) && (await abort())) return;
    turn?.controller.abort();
    // The server also notices the closed connection; this only makes it faster
    await abort();
  }, []);

  /** Send an earlier message again. It and everything after it is replaced. Says why it was not sent. */
  const resend = useCallback(
    async (entry: UserEntry, text: string, skill?: string, session = now.current.activeSession) => {
      const { client: api } = now.current;
      if (!api || !session || entry.messageId === undefined) return null;
      // The old question stays where it is. Only what was changed in it would be lost
      const kept = (why: string) => (text === entry.text ? null : why);
      if (liveTurns.current.has(session.id)) return kept("This chat is still answering.");
      try {
        await api.rewind(session.id, entry.messageId);
      } catch (err) {
        setBanner(message(err));
        return kept(message(err));
      }
      if (viewedId.current === session.id) {
        const at = timelineRef.current.findIndex((e) => e.id === entry.id);
        setTimeline(timelineRef.current.slice(0, Math.max(0, at)));
      }
      return send(text, { attachments: entry.attachments, into: session, ...(skill && { skill }) });
    },
    [send, setTimeline],
  );

  /** Enable Web search for this Chat session and re-run the question in one click. */
  const checkOnWeb = useCallback(
    async (entry: UserEntry) => {
      const { client: api, activeSession: session } = now.current;
      if (!api) return null;
      if (session && !session.web_enabled) {
        try {
          const updated = await api.updateSession(session.id, { web_enabled: true });
          replaceSession(updated);
        } catch (err) {
          setBanner(message(err));
          return null;
        }
      } else {
        setDrafts((d) => ({ ...d, web: true }));
      }
      return resend(entry, entry.text, undefined, session);
    },
    [replaceSession, resend],
  );

  /** Branch the active session from a message into a new chat and open it. */
  const forkSession = useCallback(
    async (messageId: number) => {
      const { client: api, activeSession: session } = now.current;
      if (!api || !session) return;
      try {
        const branched = await api.forkSession(session.id, messageId);
        await refreshSessions();
        if (viewedId.current === session.id) await openSession(branched);
      } catch (err) {
        setBanner(message(err));
      }
    },
    [openSession, refreshSessions],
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
        showTurn(id, { ...turn, permissionPrompt: null, stage: "working", stageStartedAt: performance.now() });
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
        const kept = done.kept_copy ? `. What was changed since then is kept in ${done.kept_copy}` : "";
        addDivider(`Put back ${done.target_path.split("/").pop()} as it was before the edit${kept}`);
        ifViewed(session.id, setSnapshots)(await api.listSnapshots(session.id));
      } catch (err) {
        ifViewed(session.id, setBanner)(message(err));
      }
    },
    [addDivider, ifViewed],
  );

  /** Archive or compress older messages: lossless `/archive`, 0-LLM `/fast-compress`, smart `/compress`, or `/checkpoint`. */
  const [checkpoint, setCheckpoint] = useState<{ id: string; note: string } | null>(null);
  const archive = useCallback(
    async (kind: "checkpoint" | "archive" | "fast-compress" | "compress", arg = "", confirmed = false) => {
      const { client: api, activeSession: session } = now.current;
      if (!api || !session || liveTurns.current.has(session.id)) return;

      if (kind === "checkpoint" && !confirmed) {
        setCheckpoint({ id: session.id, note: arg });
        return;
      }
      const context_length = findMatchingModel(now.current.models, session.active_model_id)?.context_length ?? undefined;
      let effectiveKind = kind;
      let rest = arg.trim();
      if (effectiveKind === "compress" && /^fast(?:\s+|$)/i.test(rest)) {
        effectiveKind = "fast-compress";
        rest = rest.slice(4).trim();
      }
      let allTurns = false;
      if (effectiveKind !== "checkpoint" && /^all(?:\s+|$)/i.test(rest)) {
        allTurns = true;
        rest = rest.slice(3).trim();
      }

      const controller = new AbortController();
      if (effectiveKind === "compress") {
        showTurn(session.id, {
          ...newTurn(controller, timelineRef.current, performance.now()),
          stage: "app",
          label: "Summarizing conversation...",
          shortens: true,
        });
      }
      try {
        const done =
          effectiveKind === "checkpoint"
            ? await api.checkpoint(session.id, arg, context_length)
            : effectiveKind === "archive"
              ? await api.archive(session.id, { all_turns: allTurns, context_length })
              : await api.compress(
                  session.id,
                  { mode: effectiveKind === "fast-compress" ? "fast" : "llm", focus: rest, all_turns: allTurns, context_length },
                  controller.signal,
                );
        if (effectiveKind === "compress") dropTurn(session.id);
        if (viewedId.current !== session.id) return;
        const sizes = [done.before_tokens, done.after_tokens].map((n) => (n ?? 0).toLocaleString("en")).join(" to ");
        let text: string;
        if (done.triggered === false) {
          text = `Nothing to ${effectiveKind === "archive" || effectiveKind === "checkpoint" ? "archive" : "compress"} yet, this chat is still short`;
        } else if (effectiveKind === "checkpoint") {
          text = `Task archived: ${sizes} tokens`;
        } else if (done.summary_mode === "llm") {
          text = `Chat compressed by the model: ${sizes} tokens`;
        } else if (done.summary_mode === "fast") {
          text = `Chat compressed by the app: ${sizes} tokens`;
          if (done.stopped) text += ". You stopped the model, so the app wrote the summary itself";
          else if (done.fallback_note) text += ". The model wrote no summary, so the app made one itself";
        } else {
          text = `Older messages archived: ${sizes} tokens`;
        }
        if (done.kept_reason) {
          text = done.triggered ? text + ". " + done.kept_reason : done.kept_reason;
        }
        if (done.triggered) {
          setTimeline(timelineRef.current.map((e) => (e.kind === "assistant" && e.gotLong ? { ...e, gotLong: false } : e)));
        }
        addDivider(text);
        // What the chat is made of has changed as well, not only how long it is
        setTelemetry(
          (t) =>
            t && { ...t, hot_tokens_estimate: done.after_tokens ?? 0, context_breakdown: done.context_breakdown ?? null },
        );
        ifViewed(session.id, setArchives)(await api.getArchives(session.id));
      } catch (err) {
        if (effectiveKind === "compress") dropTurn(session.id);
        if (controller.signal.aborted) ifViewed(session.id, addDivider)("Stopped");
        else ifViewed(session.id, setBanner)(message(err));
      }
    },
    [addDivider, dropTurn, ifViewed, setTimeline, showTurn, timelineRef],
  );

  const clearCompressedSummary = useCallback(async () => {
    const { client: api, activeSession: session } = now.current;
    if (!api || !session || liveTurns.current.has(session.id)) return;
    try {
      const updated = await api.clearCompressedSummary(session.id);
      if (viewedId.current !== session.id) return;
      setArchives(updated);
      addDivider("Cleared compressed session summary");
    } catch (err) {
      ifViewed(session.id, setBanner)(message(err));
    }
  }, [addDivider, ifViewed]);

  const refreshInspector = useCallback(
    async (tab: InspectorTab, rebuild = false) => {
      const { client: api, activeSession: session } = now.current;
      if (!api || !session) return;
      const { id } = session;
      try {
        if (tab === "tasks") await loadJob(id);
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
    [ifViewed, loadJob],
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

  const runChatCommand = useCallback(
    async (command: string, confirmed = false): Promise<ChatCommandResponse> => {
      const session = await ensureSession();
      const api = now.current.client;
      if (!api) throw new Error("The backend is not connected yet.");
      return api.runChatCommand(session.id, command, confirmed);
    },
    [ensureSession],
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
    const kept = await api.updateProjectPrompts({ workspace_root: isProject(path) ? path : undefined, ...patch });
    if (now.current.project === path) setProjectPrompts(kept);
  }, []);

  const refreshSkills = useCallback(async () => {
    const { client: api, project: path } = now.current;
    if (api) setSkills(await api.listSkills(isProject(path) ? path : undefined));
  }, []);
  /** The skills a message would get if it was sent now */
  const findSkill = useCallback(async (text: string, signal: AbortSignal) => {
    const { client: api, activeSession: session, mode: where, drafts: next, project: path } = now.current;
    const found = await api?.trySkills(
      text,
      {
        sessionId: session?.id,
        chatOnly: where !== "code",
        web: session?.web_enabled ?? next.web,
        workspaceRoot: isProject(path) ? path : undefined,
      },
      signal,
    );
    return found?.chosen ?? [];
  }, []);

  /** How much thinking fits the text in the message box, for the model that would answer it */
  const suggestEffort = useCallback(async (text: string, signal: AbortSignal) => {
    const { client: api, activeSession: session, provider: source, activeModelId: id, models: known } = now.current;
    if (!api || !id || !text.trim()) return null;
    const model = findMatchingModel(known, id);
    return api.suggestEffort(
      text,
      { provider: source, modelId: model?.model_id ?? id, sessionId: session?.id, contextLength: contextOf(model) || undefined },
      signal,
    );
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
      void api.openWindow();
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
      if (loaded.problem) setBanner(loaded.problem);
      void loadJobs(list);
      void loadResearches(list);
      await refreshModels();
    }
    boot().catch((err) => {
      if (!cancelled) setBootError(message(err));
    });
    return () => {
      cancelled = true;
    };
  }, [openSession, loadJobs, loadResearches, refreshModels]);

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
      used: telemetry?.active_model_id === model.model_id ? (telemetry.reasoning_level ?? "") : "",
    };
  }, [model, activeSession, drafts.effort, telemetry]);

  /** What the project says about itself, if new sessions start with it */
  const notes = useMemo(() => {
    if (!projectPrompts?.notes_file || settings?.ignored_notes?.includes(projectPrompts.workspace_root)) return null;
    return { file: projectPrompts.notes_file, tokens: projectPrompts.notes_tokens ?? 0 };
  }, [projectPrompts, settings]);

  // The server has counted a step by the time its numbers arrive, so the cost goes up while an answer is written
  const openId = activeSession?.id;
  const answering = live !== null;
  useEffect(() => {
    if (!client || provider !== "openai_compat") {
      setSpending(null);
      return;
    }
    let gone = false;
    void client.cloudUse(openId).then((use) => !gone && setSpending(use), () => {});
    return () => {
      gone = true;
    };
  }, [client, provider, openId, telemetry, answering]);

  /** What the model can hold, and from how many tokens on the app shortens a chat with it */
  const currentSession = activeSession?.active_model_id === activeModelId ? activeSession : null;
  const modelContext = contextOf(model) ||
    (telemetry?.active_model_id === activeModelId && telemetry.engine_context_length) ||
    currentSession?.online_context_length || 0;
  const longFrom = chatLimit(settings ? ownLimit(settings, model, currentSession) : (telemetry?.soft_token_cap ?? 10_000), modelContext);

  return {
    bootError, connected: client !== null, client, mode, banner, setBanner,
    settings, skills, rules, project, projects, projectPrompts, notes,
    provider, models, modelsError, modelsChecked, activeModelId, model, effort, loadingModelId,
    sessions, activeSession, timeline, live, liveStatus, job, research,
    web: activeSession?.web_enabled ?? drafts.web,
    shell: activeSession?.shell_enabled ?? drafts.shell,
    keepThinking: activeSession?.preserve_thinking ?? drafts.keepThinking,
    terminalMode: activeSession?.terminal_mode ?? drafts.terminalMode,
    telemetry, spending, modelContext, longFrom, snapshots, worklog, graph, archives, scratch, terminal,
    changeMode, newConversation, openSession, labelSession, deleteSession, forkSession, openProject, deleteProject,
    send, stop, trySmallMistakes, resend, checkOnWeb, resolvePermission, undoEdit, archive, clearCompressedSummary,
    checkpointPending: Boolean(checkpoint && checkpoint.id === activeSession?.id),
    finishCheckpoint: (confirmed: boolean) => {
      setCheckpoint(null);
      if (confirmed && checkpoint && checkpoint.id === now.current.activeSession?.id) {
        void archive("checkpoint", checkpoint.note, true);
      }
    },
    updateSession, selectModel, setEffort, changeProvider, loadModel, refreshModels,
    useBuiltIn, useOwnEngine,
    refreshInspector, runInTerminal, runChatCommand, saveSettings, savePrompts, refreshSkills, findSkill, suggestEffort, revokeRule, refreshRules,
    searchChats, findFiles, loadAttachment,
  };
}

export type Harness = ReturnType<typeof useHarness>;
