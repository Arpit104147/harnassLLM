import { type CSSProperties, lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Coins, Download, FilePen, Folder, GitBranch, Layers, PanelLeft, PanelRight, Upload, X } from "lucide-react";
import { pickWorkspaceViaDesktopDialog } from "./api/client";
import type { ChatSpace } from "./api/v049";
import { CommandPalette, type PaletteAction } from "./components/CommandPalette";
import { ConfirmDialog } from "./components/ConfirmDialog";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { ArtifactPane, type ArtifactInput } from "./features/artifacts/ArtifactPane";
import { Composer, type Written, justText } from "./features/composer/Composer";
import { ModelMenu } from "./features/composer/ModelMenu";
import { ChatTitle } from "./features/conversation/ChatTitle";
import { Conversation, type ConversationActions } from "./features/conversation/Conversation";
import { Ideas, Welcome } from "./features/conversation/Welcome";
import { ContextPopover } from "./features/details/ContextPopover";
import { DetailsPanel } from "./features/details/DetailsPanel";
import { DownloadsButton } from "./features/models/DownloadsButton";
import { ModelsNav } from "./features/models/ModelsNav";
import { LoadWindow } from "./features/models/load/LoadWindow";
import { type ModelsPage, ModelsScreen } from "./features/models/ModelsScreen";
import { useEngineOverview, useOfficialEngines } from "./features/models/useModels";
import { useDownloads, useModelSearch } from "./features/models/useModelSearch";
import { SHOW_IT } from "./features/pictures/copied";
import { LOOKS } from "./features/settings/DesignPage";
import { SettingsDialog, type SettingsSection } from "./features/settings/SettingsDialog";
import { FirstSetup } from "./features/setup/FirstSetup";
import { useFirstSetup } from "./features/setup/useFirstSetup";
import { EngineCard, modelSentence, modelState, useCanStepIn } from "./features/sidebar/EngineCard";
import { UpdateCover, UpdateNotice } from "./features/updates/UpdateNotice";
import { useAppUpdate } from "./features/updates/useAppUpdate";
import { OpenProjectDialog } from "./features/sidebar/OpenProjectDialog";
import { SCREENS } from "./features/sidebar/Rail";
import { type Screen, Sidebar } from "./features/sidebar/Sidebar";
import { SkillsScreen } from "./features/skills/SkillsScreen";
import { SpaceDialog } from "./features/spaces/SpaceDialog";
import { VoiceBar } from "./features/voice/VoiceBar";
import { type Reader, ReaderContext } from "./features/voice/ReadAloud";
import { useVoice } from "./features/voice/useVoice";
import { CloseQuestion } from "./features/editor/CloseQuestion";
import type { EditorScreenApi } from "./features/editor/EditorScreen";
import { useWindowClose } from "./features/editor/useWindowClose";
import { docName, isDirty, useEditor } from "./state/useEditor";
import { type InspectorTab, useHarness } from "./state/useHarness";
import { isBegun } from "./state/useJob";
import { ResearchView } from "./features/research/ResearchView";
import { AgentsNotice } from "./features/settings/AgentsNotice";
import { followUps, isWorking } from "./features/research/report";
import { costWords } from "./utils/cloudKeys";
import { LOOK_IDS, setThemeChoice, useLook, useReadingWidth, useTheme, useVisualEffects } from "./utils/appearance";
import { modelName } from "./utils/describe";
import { chatToMarkdown, saveTextFile } from "./utils/exportChat";
import { contextUse } from "./utils/models";
import { watchWindowDrops } from "./utils/outsideFiles";
import { noteProblem, problemForm } from "./utils/problems";
import { userNames } from "./utils/profile";
import { workspaceDisplayName } from "./utils/workspace";

type OpenDialog = { kind: "palette" | "project" | "editor-project" | "find-file" } | { kind: "settings"; section: SettingsSection; withKey?: boolean };

// The editor is only fetched when it is opened
const EditorScreen = lazy(() => import("./features/editor/EditorScreen").then((m) => ({ default: m.EditorScreen })));
const EditorNav = lazy(() => import("./features/editor/EditorNav").then((m) => ({ default: m.EditorNav })));
const FindFile = lazy(() => import("./features/editor/FindFile").then((m) => ({ default: m.FindFile })));

const SCREEN_KEY = "harnass_screen";
/** What was typed but not sent when the app started itself again */
const UNSENT_KEY = "harnass_unsent";
const NARROW = "(max-width: 860px)";
const isNarrow = () => window.matchMedia?.(NARROW).matches ?? false;

export function App() {
  const h = useHarness();
  const canStepIn = useCanStepIn(h);
  const theme = useTheme();
  const toggleTheme = () => setThemeChoice(theme === "light" ? "dark" : "light");
  const [look, setLook] = useLook();
  const [visualEffects, setVisualEffects] = useVisualEffects();
  const [readingWidth, setReadingWidth] = useReadingWidth();
  const [dialog, setDialog] = useState<OpenDialog | null>(null);
  const [panel, setPanel] = useState<InspectorTab | null>(null);
  const [contextOpen, setContextOpen] = useState(false);
  const contextBtnRef = useRef<HTMLButtonElement | null>(null);
  const dragDepthRef = useRef(0);
  const [draggingFiles, setDraggingFiles] = useState(false);
  const [incomingFiles, setIncomingFiles] = useState<{ id: number; files: File[] } | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(() => !isNarrow());
  const [draft, setDraft] = useState<{ id: number; text: string } | null>(null);
  const [returned, setReturned] = useState<{ id: number; written: Written } | null>(null);
  /** A message that did not reach the server is saved nowhere, so it goes back into the message box. */
  const orBack = useCallback(async (sent: Promise<string | null>, written: Written) => {
    if ((await sent) !== null) setReturned({ id: Date.now(), written });
  }, []);

  const [typedBefore] = useState(() => window.localStorage.getItem(UNSENT_KEY) ?? "");
  useEffect(() => window.localStorage.removeItem(UNSENT_KEY), []);
  const unsent = useRef(justText(typedBefore));

  /** What is shown instead of the conversation */
  const [page, setPage] = useState<ModelsPage | "skills" | "editor" | null>(() =>
    window.localStorage.getItem(SCREEN_KEY) === "editor" ? "editor" : null,
  );
  const modelsPage = page === "skills" || page === "editor" ? null : page;
  const inEditor = page === "editor";
  const screen: Screen = inEditor ? "editor" : modelsPage ? "models" : h.mode;
  // The design "Rooms" gives each screen a colour of its own
  useLayoutEffect(() => document.documentElement.setAttribute("data-room", screen), [screen]);
  const [overview, askEngine] = useEngineOverview(h.client);
  const official = useOfficialEngines(h.client, modelsPage !== null);
  const search = useModelSearch(h.client, page === "search");
  const downloads = useDownloads(h.client);
  const [wanted, setWanted] = useState<string | null>(null);
  // The model whose window to load it is open over the chat
  const [toLoad, setToLoad] = useState<string | null>(null);
  // Only the app's own engine lets the app say how much a model can hold
  const ownModel = h.model?.provider === "llamacpp" ? h.model.model_id : null;
  const loadOwnModel = ownModel ? () => setToLoad(ownModel) : undefined;
  // The desktop window does not hand dropped files to the page, so these come another way
  const conversationShown = page === null;
  useEffect(() => {
    if (!conversationShown) return;
    return watchWindowDrops(setDraggingFiles, ({ files, problem }) => {
      if (files.length) setIncomingFiles({ id: Date.now(), files });
      if (problem) h.setBanner(problem);
    });
  }, [conversationShown, h.setBanner]);
  const withoutModel = h.provider === "llamacpp" && h.modelsChecked && h.models.length === 0;
  const setup = useFirstSetup(h.client, withoutModel, ({ step, model_id }) => {
    downloads.refresh();
    askEngine();
    if (step === "done") void h.refreshModels().then(() => h.selectModel(model_id));
  });
  const contextLength = h.model?.context_length ?? undefined;
  // What fits whole into a message depends on the model
  const inspectFile = useMemo(() => {
    const api = h.client;
    return api ? (file: File) => api.inspectFile(file, contextLength) : undefined;
  }, [h.client, contextLength]);

  const { mode, live, activeSession, timeline } = h;
  const [artifact, setArtifact] = useState<ArtifactInput | null>(null);
  const [spaces, setSpaces] = useState<ChatSpace[]>([]);
  const [spaceDialog, setSpaceDialog] = useState<{ open: boolean; space: ChatSpace | null }>({
    open: false,
    space: null,
  });
  const [confirmWorktreeDiscard, setConfirmWorktreeDiscard] = useState(false);
  const startChatInSpace = useCallback(
    (spaceId: string) => {
      if (!h.client) return;
      void h.client
        .createSession({
          title: "New Session",
          active_model_id: h.activeModelId || "local-model",
          provider: h.provider,
          web_enabled: h.web,
          shell_enabled: h.shell,
          chat_only: true,
          research: false,
          space_id: spaceId,
          data_analysis_enabled: false,
          isolate_worktree: false,
          terminal_mode: h.terminalMode,
          reasoning_mode: "fast",
          reasoning_level: "",
          preserve_thinking: h.keepThinking,
          rollover_mode: h.settings?.rollover_mode ?? "auto",
          auto_rollover_strategy: h.settings?.auto_rollover_strategy ?? "archive",
        })
        .then((created) => {
          setPage(null);
          void h.openSession(created);
        })
        .catch((err) => h.setBanner(String(err?.message ?? err)));
    },
    [h],
  );
  const activeSpace = activeSession?.space_id
    ? spaces.find((s) => s.id === activeSession.space_id) ?? null
    : null;

  const refreshSpaces = useCallback(async () => {
    if (!h.client) return;
    try {
      setSpaces(await h.client.listSpaces());
    } catch {
      // non-fatal during boot
    }
  }, [h.client]);
  useEffect(() => {
    void refreshSpaces();
  }, [refreshSpaces]);

  const voice = useVoice({
    client: h.client,
    onSaid: (text) => void h.send(text),
    onMissing: () => setPage("voice"),
  });
  // In voice mode, the app reads the answer out while it is being written
  const said = useRef({ answer: "", length: 0, asked: false });
  useEffect(() => {
    if (!voice.active) return;
    if (!live) {
      if (said.current.answer) voice.endAnswer();
      said.current = { answer: "", length: 0, asked: false };
      return;
    }
    const answer = String(live.answer.id);
    const text = live.answer.parts
      .filter((p) => p.kind === "text")
      .map((p) => p.text)
      .join("\n\n");
    const first = said.current.answer !== answer;
    if (first) {
      said.current = { answer, length: 0, asked: false };
      voice.quiet(); // who asks something new does not want to hear the rest of the old answer
    }
    if (text.length > said.current.length) {
      voice.answer(text.slice(said.current.length), said.current.length === 0);
      said.current.length = text.length;
    }
    const waits = Boolean(live.permissionPrompt);
    if (waits && !said.current.asked) voice.notice("I need your permission on the screen.");
    said.current.asked = waits;
  }, [voice.active, live, voice.answer, voice.endAnswer, voice.notice, voice.quiet]);
  const reader = useMemo<Reader>(
    () => ({ reading: voice.reading, read: voice.read, quiet: voice.quiet }),
    [voice.reading, voice.read, voice.quiet],
  );

  const editor = useEditor(h.client, h.project, inEditor);
  const updates = useAppUpdate(h.client, h.settings?.check_app_updates ?? false, {
    inTheWay:
      Object.keys(h.liveStatus).length > 0
        ? "An answer is still being written."
        : editor.dirty > 0
          ? "There is unsaved text in the editor."
          : overview?.download.running || downloads.items.some((d) => d.state === "running")
            ? "Another download is still running."
            : overview?.tuning.running
              ? "The app still looks for the fastest settings."
              : null,
    beforeRestart: () => window.localStorage.setItem(UNSENT_KEY, unsent.current.text),
  });
  const editorScreen = useRef<EditorScreenApi | null>(null);
  // Once opened it stays, hidden, so that undo still works after a look at another mode
  const editorSeen = useRef(false);
  editorSeen.current ||= inEditor;
  /** Projects added from the editor, which the lists of Code mode learn after a restart */
  const [addedProjects, setAddedProjects] = useState<string[]>([]);
  const windowClose = useWindowClose(editor.dirty > 0);
  useEffect(() => window.localStorage.setItem(SCREEN_KEY, inEditor ? "editor" : ""), [inEditor]);
  const closeDialog = useCallback(() => setDialog(null), []);
  const openSettings = (section: SettingsSection) => setDialog({ kind: "settings", section });
  const report = () => openSettings("help");
  // What went wrong before the user reports it often says more than the last thing they saw
  useEffect(() => {
    if (h.banner) noteProblem("Shown to the user", h.banner);
  }, [h.banner]);
  useEffect(() => {
    // Whatever fails without anybody listening is at least shown
    const show = (e: PromiseRejectionEvent) => {
      if (e.reason?.name !== "AbortError") h.setBanner(String(e.reason?.message ?? e.reason));
    };
    window.addEventListener("unhandledrejection", show);
    return () => window.removeEventListener("unhandledrejection", show);
  }, [h.setBanner]);
  // A preview belongs to the chat it was opened in, and so does its "Fix this error"
  const chatBefore = useRef(activeSession?.id);
  useEffect(() => {
    if (chatBefore.current && chatBefore.current !== activeSession?.id) setArtifact(null);
    chatBefore.current = activeSession?.id;
  }, [activeSession?.id]);
  const user = userNames(h.settings);
  const startWord = mode === "chat" ? "New chat" : mode === "research" ? "New research" : "New session";
  const title = activeSession?.title || startWord;
  const use = contextUse(h.telemetry, h.longFrom);
  const chatCost = costWords(h.spending?.chat);
  const changedFiles = new Set(h.snapshots.map((s) => s.target_path)).size;

  useEffect(() => {
    setContextOpen(false);
  }, [activeSession?.id]);

  useEffect(() => {
    const clearDrag = () => {
      dragDepthRef.current = 0;
      setDraggingFiles(false);
    };
    window.addEventListener("dragend", clearDrag);
    window.addEventListener("blur", clearDrag);
    return () => {
      window.removeEventListener("dragend", clearDrag);
      window.removeEventListener("blur", clearDrag);
    };
  }, []);

  /** On a small window the sidebar covers the chat, so it closes after a choice. */
  const thenShowChat = <A extends unknown[]>(run: (...args: A) => void) => (...args: A) => {
    run(...args);
    setPage(null);
    if (isNarrow()) setSidebarOpen(false);
  };

  const changeScreen = (next: Screen) => {
    if (next === "models") setPage(modelsPage ?? "all");
    else if (next === "editor") setPage("editor");
    else {
      setPage(null);
      h.changeMode(next);
    }
  };

  const openProject = useCallback(async () => {
    if (!window.__TAURI_INTERNALS__) {
      setDialog({ kind: "project" });
      return;
    }
    const chosen = await pickWorkspaceViaDesktopDialog();
    if (chosen) {
      await h.openProject(chosen).catch((err) => h.setBanner(String(err?.message ?? err)));
    }
  }, [h.openProject, h.setBanner]);

  const addEditorProject = async (path: string) => {
    const known = await h.client!.addWorkspace(path);
    setAddedProjects(known.workspaces);
    editor.chooseProject(known.workspace_root);
  };
  const openEditorProject = async () => {
    if (!window.__TAURI_INTERNALS__) return setDialog({ kind: "editor-project" });
    const chosen = await pickWorkspaceViaDesktopDialog();
    if (chosen) await addEditorProject(chosen).catch((err) => h.setBanner(String(err?.message ?? err)));
  };
  const findFile = () => {
    setPage("editor");
    setDialog({ kind: "find-file" });
  };

  const exportChat = useCallback(() => {
    const name = title.replace(/[^\p{L}\p{N}]+/gu, "-").replace(/^-+|-+$/g, "") || "chat";
    saveTextFile(`${name}.md`, chatToMarkdown(title, timeline));
  }, [title, timeline]);

  const runCommand = (cmd: string, arg: string) => {
    switch (cmd) {
      case "/checkpoint":
        return void h.archive("checkpoint", arg);
      case "/archive":
        return void h.archive("archive", arg);
      case "/fast-compress":
        return void h.archive("fast-compress", arg);
      case "/compress":
        return void h.archive("compress", arg);
      case "/web":
        return void h.updateSession({ web_enabled: !h.web });
      case "/commands":
        return void h.updateSession({ shell_enabled: !h.shell });
      case "/remember":
        if (arg.trim()) {
          void h.client
            ?.createMemory({ content: arg.trim(), category: "fact", pinned: false })
            .then(() => h.setBanner(`Remembered: ${arg.trim()}`))
            .catch((err) => h.setBanner(String(err?.message ?? err)));
        } else {
          openSettings("memory");
        }
        return;
      case "/forget":
        if (arg.trim()) {
          void h.client
            ?.clearMemories(arg.trim())
            .then((res) => h.setBanner(`Forgot ${res.deleted} matching memor${res.deleted === 1 ? "y" : "ies"}.`))
            .catch((err) => h.setBanner(String(err?.message ?? err)));
        } else {
          openSettings("memory");
        }
        return;
      case "/graph":
        setPanel("map");
        return void h.refreshInspector("map", true);
      case "/clear":
        return h.newConversation();
      case "/export":
        return exportChat();
      case "/skills":
        return setPage("skills");
      case "/plan":
        return setDraft({ id: Date.now(), text: "/plan " });
    }
  };
  const makeJob = (goal: string) => {
    setPanel("tasks");
    return h.job.make(goal);
  };

  // A browser keeps Ctrl+N and the digits for itself, so there these only work in the app's own window
  const shortcuts = useRef<Record<string, () => void>>({});
  shortcuts.current = {
    b: () => setSidebarOpen((open) => !open),
    ...(page === null || page === "skills" ? { n: thenShowChat(() => h.newConversation()) } : {}),
    ...Object.fromEntries(SCREENS.map(([id], at) => [String(at + 1), () => changeScreen(id)])),
  };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setDialog((open) => (open?.kind === "palette" ? null : { kind: "palette" }));
      } else if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && !dialog && shortcuts.current[e.key.toLowerCase()]) {
        e.preventDefault();
        shortcuts.current[e.key.toLowerCase()]();
      } else if (e.key === "Escape" && !e.defaultPrevented && !dialog && !inEditor && live) {
        void h.stop();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [dialog, inEditor, live, h.stop]);

  // The menu marks the loaded model, so it follows the built-in engine
  const engineState = `${overview?.status.model_id} ${overview?.status.state}`;
  useEffect(() => {
    if (h.provider === "llamacpp") void h.refreshModels();
  }, [engineState, downloads.finished, h.provider, h.refreshModels]);

  const job = h.job.current;
  const jobIsOpen = job !== null && job.status !== "done" && isBegun(job);
  const openCodeFile = useCallback(
    (rawPath: string) => {
      if (!h.project) return;
      const root = h.project.replace(/[\\/]+$/, "");
      const rel = rawPath.startsWith(root) ? rawPath.slice(root.length).replace(/^[\\/]+/, "") : rawPath;
      if (!rel) return;
      if (editor.project !== h.project) editor.chooseProject(h.project);
      editor.open(rel);
      setPage("editor");
    },
    [h.project, editor.project, editor.chooseProject, editor.open],
  );

  const conversationActions: ConversationActions = useMemo(
    () => ({
      undoEdit: (step) => void h.undoEdit(step),
      openFile: mode === "code" && h.project ? openCodeFile : undefined,
      resend: (entry, text, skill) => void orBack(h.resend(entry, text, skill), justText(text)),
      checkOnWeb: mode === "chat" ? (entry) => void orBack(h.checkOnWeb(entry), justText(entry.text)) : undefined,
      continueAnswer: jobIsOpen ? undefined : () => void h.send("Continue exactly where you stopped."),
      shorten: (way) => void h.archive(way),
      showPicture: () => void h.send(SHOW_IT, { skill: "show-it" }),
      fork: (messageId) => void h.forkSession(messageId),
      openTasks: () => setPanel("tasks"),
      openParent: (parentId) => {
        const parent = h.sessions.find((s) => s.id === parentId);
        if (parent) void h.openSession(parent);
      },
      answerMemoryNote: h.client
        ? (note, deed) => h.client!.answerMemoryNote(note.memory_id, note.messageId, deed)
        : undefined,
      resolvePermission: (scope, note) => void h.resolvePermission(scope, note),
      loadAttachment: h.loadAttachment,
      runCommand: mode === "chat" ? h.runChatCommand : undefined,
      sendCommandOutput:
        mode === "chat"
          ? (command, output) =>
              void h.send(`Output of \`${command}\`:\n\`\`\`text\n${output.slice(0, 8000)}\n\`\`\``)
          : undefined,
      previewArtifact: (input) => setArtifact(input),
    }),
    [h.undoEdit, h.client, h.project, openCodeFile, h.resend, h.checkOnWeb, h.send, h.archive, h.forkSession, h.sessions, h.openSession, h.resolvePermission, h.loadAttachment, h.runChatCommand, jobIsOpen, mode],
  );

  const research = mode === "research" && activeSession?.research ? h.research.current : null;
  const chat = research ? followUps(timeline, research.question) : timeline;
  /** The next message starts a research: there is none yet, and nothing was asked */
  const startsResearch = mode === "research" && !research && !timeline.some((e) => e.kind === "user");
  // A next question of a report starts once the new, empty conversation is there
  const [askNext, setAskNext] = useState("");
  const startResearch = h.research.start;
  useEffect(() => {
    if (!askNext || !startsResearch) return;
    setAskNext("");
    void startResearch(askNext);
  }, [askNext, startsResearch, startResearch]);

  const missing = h.modelsError ? "server" : withoutModel || setup.running ? "model" : null;
  /** Nothing was said yet: the message box stands in the middle, between the greeting and some ideas */
  const atStart = timeline.length === 0 && !live && !research && !missing && !activeSession?.parent_session_id;

  const actions: PaletteAction[] = [
    { id: "new", label: startWord, hint: "/clear", run: () => h.newConversation() },
    ...(["chat", "research", "code"] as const)
      .filter((other) => other !== mode)
      .map((other) => ({
        id: `mode-${other}`,
        label: `Go to ${other[0].toUpperCase()}${other.slice(1)}`,
        run: () => h.changeMode(other),
      })),
    { id: "editor", label: "Open the editor", run: () => setPage("editor") },
    { id: "project", label: "Open a project", run: () => void openProject() },
    {
      id: "web",
      label: `Turn web search ${h.web ? "off" : "on"}`,
      hint: "/web",
      run: () => runCommand("/web", ""),
    },
    ...(mode === "chat"
      ? [
          {
            id: "commands",
            label: `Turn terminal commands ${h.shell ? "off" : "on"}`,
            hint: "/commands",
            run: () => runCommand("/commands", ""),
          },
        ]
      : []),
    { id: "archive-now", label: "Archive older messages (0 LLM)", hint: "/archive", run: () => runCommand("/archive", "") },
    { id: "fast-compress", label: "Fast compress summary + archive (0 LLM)", hint: "/fast-compress", run: () => runCommand("/fast-compress", "") },
    { id: "compress", label: "Smart compress summary + archive", hint: "/compress", run: () => runCommand("/compress", "") },
    ...(mode === "code"
      ? [
          {
            id: "new-worktree",
            label: "New session in isolated Git worktree",
            run: () => {
              if (!h.client) return;
              void h.client
                .createSession({
                  title: "New Session",
                  active_model_id: h.activeModelId || "local-model",
                  provider: h.provider,
                  workspace_root: h.project !== "." ? h.project : undefined,
                  web_enabled: h.web,
                  shell_enabled: false,
                  chat_only: false,
                  research: false,
                  space_id: "",
                  data_analysis_enabled: false,
                  isolate_worktree: true,
                  terminal_mode: h.terminalMode,
                  reasoning_mode: "fast",
                  reasoning_level: "",
                  preserve_thinking: h.keepThinking,
                  rollover_mode: h.settings?.rollover_mode ?? "auto",
                  auto_rollover_strategy: h.settings?.auto_rollover_strategy ?? "archive",
                })
                .then((created) => {
                  setPage(null);
                  void h.openSession(created);
                })
                .catch((err) => h.setBanner(String(err?.message ?? err)));
            },
          },
          { id: "checkpoint", label: "Start the next task fresh", hint: "/checkpoint", run: () => runCommand("/checkpoint", "") },
          { id: "tasks", label: "Show the tasks of the long job", run: () => setPanel("tasks") },
          { id: "changes", label: "Show changed files", run: () => setPanel("changes") },
          { id: "git", label: "Open Git panel", run: () => setPanel("git") },
          { id: "servers", label: "Open dev servers panel", run: () => setPanel("servers") },
          { id: "notes", label: "Show the notes for the next model", run: () => setPanel("notes") },
          { id: "map", label: "Show the project map", run: () => setPanel("map") },
          { id: "terminal", label: "Open the terminal", run: () => setPanel("terminal") },
        ]
      : []),
    { id: "memory", label: "Manage cross-chat memory", hint: "/remember", run: () => openSettings("memory") },
    { id: "voice", label: "Voice mode on or off", run: () => voice.toggle() },
    { id: "voice-settings", label: "Voice settings", run: () => openSettings("voice") },
    { id: "archive", label: "Browse archived messages", run: () => setPanel("archive") },
    { id: "usage", label: "Show what this chat used and cost", run: () => setPanel("usage") },
    { id: "models", label: "Models on this computer", run: () => setPage("all") },
    { id: "find-models", label: "Find and download models", run: () => setPage("search") },
    { id: "engine", label: "Choose or download an engine", run: () => setPage("engine") },
    { id: "export", label: "Save this conversation as Markdown", hint: "/export", run: exportChat },
    { id: "skills", label: "Skills", run: () => setPage("skills") },
    { id: "settings", label: "Settings", run: () => openSettings("profile") },
    { id: "tools", label: "Extra tools (MCP)", run: () => openSettings("tools") },
    { id: "report", label: "Report a problem", run: report },
    {
      id: "visual-fx",
      label: `Turn animations ${visualEffects ? "off" : "on"}`,
      run: () => setVisualEffects(!visualEffects),
    },
    {
      id: "reading-width",
      label: `Switch to ${readingWidth === "standard" ? "wide" : "standard"} reading width`,
      run: () => setReadingWidth(readingWidth === "standard" ? "wide" : "standard"),
    },
    { id: "theme", label: `Switch to ${theme === "light" ? "dark" : "light"} theme`, run: toggleTheme },
    ...LOOK_IDS.filter((id) => id !== look).map((id) => ({
      id: `look-${id}`,
      label: `Change the design to ${LOOKS[id][0]}`,
      run: () => setLook(id),
    })),
  ];

  if (h.bootError) {
    return (
      <main className="boot" role="alert">
        <h1>harnassLLM could not start</h1>
        <p>{h.bootError}</p>
        <div className="field-row">
          <button type="button" className="btn primary" onClick={() => window.location.reload()}>
            Try again
          </button>
          <a className="btn" href={problemForm()} target="_blank" rel="noreferrer">
            Report it
          </a>
        </div>
      </main>
    );
  }
  if (!h.connected) return <main className="boot" aria-busy="true" aria-label="Starting" />;

  const banner = (
    <>
      <AgentsNotice client={h.client} onOpen={() => openSettings("agents")} />
      {h.banner && (
        <div className="banner" role="alert">
          <span>{h.banner}</span>
          <button type="button" className="ghost-btn" aria-label="Dismiss" onClick={() => h.setBanner(null)}>
            <X size={15} />
          </button>
        </div>
      )}
    </>
  );
  const showSidebar = !sidebarOpen && (
    <button
      type="button"
      className="ghost-btn"
      aria-label="Show the sidebar"
      title="Show the sidebar"
      onClick={() => setSidebarOpen(true)}
    >
      <PanelLeft size={16} />
    </button>
  );

  const downloadsButton = (
    <DownloadsButton
      downloads={downloads}
      onShow={(id) => {
        setWanted(id);
        setPage("all");
      }}
    />
  );

  return (
    <div
      className={`app ${sidebarOpen ? "" : "no-sidebar"} ${panel && !page ? "with-details" : ""} ${
        artifact && !page ? "with-preview" : ""
      }`}
    >
      <Sidebar
        mode={mode}
        screen={screen}
        open={sidebarOpen}
        model={modelState(h, overview)}
        onChangeScreen={changeScreen}
        editorNav={
          inEditor && (
            <Suspense fallback={<div className="grow" />}>
              <ErrorBoundary title="The files of the editor" onReport={report}>
                <EditorNav
                  editor={editor}
                  projects={[
                    ...h.projects,
                    ...h.sessions.filter((s) => !s.chat_only).map((s) => s.workspace_root),
                    ...addedProjects,
                  ]}
                  onOpenProject={() => void openEditorProject()}
                  onOpenFile={() => isNarrow() && setSidebarOpen(false)}
                  onFindFile={findFile}
                />
              </ErrorBoundary>
            </Suspense>
          )
        }
        modelsNav={
          <ModelsNav
            page={modelsPage ?? "all"}
            search={search}
            engineUpdate={official.official?.updates}
            onOpen={(next) => {
              setWanted(null);
              setPage(next);
              if (isNarrow()) setSidebarOpen(false);
            }}
          />
        }
        sessions={h.sessions}
        activeSessionId={activeSession?.id ?? null}
        liveStatus={h.liveStatus}
        jobProgress={{ ...h.job.progress, ...h.research.progress }}
        projects={h.projects}
        project={h.project}
        engineCard={
          <EngineCard
            h={h}
            overview={overview}
            showBuiltIn={modelsPage !== null}
            canStepIn={canStepIn}
            onSetUp={() => openSettings("servers")}
            onEngineChanged={askEngine}
          />
        }
        updateNotice={<UpdateNotice updates={updates} />}
        theme={theme}
        onSearch={h.searchChats}
        onOpen={thenShowChat((s) => void h.openSession(s))}
        onNew={thenShowChat((project) => h.newConversation(project))}
        onLabel={(id, patch) => void h.labelSession(id, patch)}
        onDelete={h.deleteSession}
        onOpenProject={() => void openProject()}
        onDeleteProject={h.deleteProject}
        spaces={spaces}
        activeSpaceId={activeSession?.space_id || undefined}
        onNewSpace={() => setSpaceDialog({ open: true, space: null })}
        onOpenSpace={(space) => setSpaceDialog({ open: true, space })}
        onNewChatInSpace={startChatInSpace}
        skillsOpen={page === "skills"}
        onOpenSkills={() => {
          setPage("skills");
          if (isNarrow()) setSidebarOpen(false);
        }}
        onOpenSettings={() => openSettings("profile")}
        user={user}
        onOpenProfile={() => openSettings("profile")}
        onToggleTheme={toggleTheme}
        onHide={() => setSidebarOpen(false)}
      />

      {editorSeen.current && (
        <main className="main" hidden={!inEditor}>
          {showSidebar && <div className="page-bar">{showSidebar}</div>}
          {banner}
          <ErrorBoundary title="The editor" onReport={report}>
            <Suspense fallback={null}>
              <EditorScreen editor={editor} visible={inEditor} onFindFile={findFile} apiRef={editorScreen} />
            </Suspense>
          </ErrorBoundary>
        </main>
      )}

      {inEditor ? null : page ? (
        <main className="main">
          {showSidebar && <div className="page-bar">{showSidebar}</div>}
          {banner}
          <ErrorBoundary key={page} title={modelsPage ? "The Models screen" : "The Skills screen"} onReport={report}>
            {modelsPage ? (
              <ModelsScreen
                h={h}
                page={modelsPage}
                overview={overview}
                search={search}
                downloads={downloads}
                downloadsButton={downloadsButton}
                wanted={wanted}
                official={official}
                onEngineChanged={askEngine}
                onVoiceSettings={() => openSettings("voice")}
                onUse={(id) => {
                  setPage(null);
                  void h.useBuiltIn(id);
                }}
              />
            ) : (
              <SkillsScreen h={h} />
            )}
          </ErrorBoundary>
        </main>
      ) : (
          <main
            className={`main ${draggingFiles ? "file-drop-active" : ""} ${atStart ? "start" : ""}`}
            onDragEnter={(e) => {
              if (!e.dataTransfer.types.includes("Files")) return;
              e.preventDefault();
              dragDepthRef.current += 1;
              setDraggingFiles(true);
            }}
            onDragOver={(e) => {
              if (!e.dataTransfer.types.includes("Files")) return;
              e.preventDefault();
            }}
            onDragLeave={(e) => {
              if (!e.dataTransfer.types.includes("Files")) return;
              dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
              if (dragDepthRef.current === 0) setDraggingFiles(false);
            }}
            onDrop={(e) => {
              if (!e.dataTransfer.types.includes("Files")) return;
              e.preventDefault();
              dragDepthRef.current = 0;
              setDraggingFiles(false);
              const dropped = [...e.dataTransfer.files];
              if (dropped.length) setIncomingFiles({ id: Date.now(), files: dropped });
            }}
          >
            {atStart && (
              <div className="hold" aria-hidden="true">
                <i />
                <i />
              </div>
            )}
            {draggingFiles && (
              <div className="drop-overlay" role="status" aria-live="polite">
                <div className="drop-overlay-card">
                  <Upload size={26} />
                  <strong>Drop files to attach</strong>
                  <span>PDF, Word, LibreOffice, text, or images</span>
                </div>
              </div>
            )}
            <header className="topbar">
              {showSidebar}
              <ChatTitle
                title={title}
                editable={Boolean(activeSession)}
                onRename={(next) => activeSession && void h.labelSession(activeSession.id, { title: next })}
              />
              {mode === "chat" && activeSpace && (
                <button
                  type="button"
                  className="chip static topbar-space-pill"
                  title={activeSpace.description || `Open Space: ${activeSpace.name}`}
                  onClick={() => setSpaceDialog({ open: true, space: activeSpace })}
                >
                  <Layers size={13} />
                  {activeSpace.name}
                </button>
              )}
              {mode === "code" && (
                <span className="chip static" title={h.project}>
                  <Folder size={13} />
                  {workspaceDisplayName(h.project)}
                </span>
              )}
              {mode === "code" && activeSession?.worktree_branch && (
                <span className="v049-worktree-chip">
                  <GitBranch size={13} />
                  <span>{activeSession.worktree_branch}</span>
                  <button
                    type="button"
                    className="ghost-btn"
                    title="Review worktree diff vs base branch"
                    onClick={() =>
                      void h.client
                        ?.worktreeDiff(activeSession.id)
                        .then((r) => setArtifact({ title: `Worktree diff (${activeSession.worktree_branch})`, lang: "diff", code: r.diff || "(no changes)" }))
                        .catch((err) => h.setBanner(String(err?.message ?? err)))
                    }
                  >
                    Diff
                  </button>
                  <button
                    type="button"
                    className="ghost-btn"
                    title="Squash-merge worktree into base branch"
                    onClick={() =>
                      void h.client
                        ?.worktreeMerge(activeSession.id)
                        .then(() => h.setBanner("Worktree merged into base branch."))
                        .catch((err) => h.setBanner(String(err?.message ?? err)))
                    }
                  >
                    Merge
                  </button>
                  <button
                    type="button"
                    className="ghost-btn"
                    title="Discard temporary worktree"
                    onClick={() => setConfirmWorktreeDiscard(true)}
                  >
                    Discard
                  </button>
                </span>
              )}
              <span className="grow" />
              {downloads.items.some((d) => d.state === "running" || d.state === "failed") && downloadsButton}
              {mode === "code" && changedFiles > 0 && (
                <button type="button" className="btn plain" onClick={() => setPanel("changes")}>
                  <FilePen size={15} />
                  <span>
                    {changedFiles}
                    <span className="words">{changedFiles === 1 ? " changed file" : " changed files"}</span>
                  </span>
                </button>
              )}
              {chatCost && (
                <button
                  type="button"
                  className="btn plain"
                  aria-label={`This chat has cost ${chatCost}`}
                  title={`This chat has cost about ${chatCost} so far, without tax`}
                  onClick={() => setPanel("context")}
                >
                  <Coins size={15} />
                  <span>{chatCost}</span>
                </button>
              )}
              {use.used > 0 && (
                <button
                  ref={contextBtnRef}
                  type="button"
                  className="btn plain"
                  aria-haspopup="dialog"
                  aria-expanded={contextOpen}
                  title={`${use.used.toLocaleString()} of ${use.limit.toLocaleString()} tokens`}
                  onClick={() => setContextOpen((open) => !open)}
                >
                  <span className="ring" style={{ "--share": `${use.percent}%` } as CSSProperties} aria-hidden="true" />
                  <span>
                    {use.percent}%<span className="words"> of context</span>
                  </span>
                </button>
              )}
              <ContextPopover
                anchor={contextBtnRef}
                telemetry={h.telemetry}
                limit={h.longFrom}
                away={Boolean(h.model?.service)}
                open={contextOpen && use.used > 0}
                onClose={() => setContextOpen(false)}
                onDetails={() => setPanel("context")}
              />
              {timeline.length > 0 && (
                <button
                  type="button"
                  className="ghost-btn"
                  aria-label="Save this conversation"
                  title="Save this conversation as Markdown"
                  onClick={exportChat}
                >
                  <Download size={16} />
                </button>
              )}
              {/* In Code mode, the bar at the right edge does this */}
              {mode !== "code" && (
                <button
                  type="button"
                  className="ghost-btn"
                  aria-label="Details"
                  aria-pressed={panel !== null}
                  title={panel ? "Hide details" : "Show details"}
                  onClick={() => setPanel((open) => (open ? null : "context"))}
                >
                  <PanelRight size={17} />
                </button>
              )}
            </header>

            {banner}

            <ErrorBoundary key={activeSession?.id ?? "new"} title="This conversation" onReport={report}>
              <ReaderContext.Provider value={reader}>
                <Conversation
                  timeline={chat}
                  parentSession={
                    activeSession?.parent_session_id
                      ? {
                          id: activeSession.parent_session_id,
                          title:
                            h.sessions.find((s) => s.id === activeSession.parent_session_id)?.title ??
                            "parent chat",
                        }
                      : null
                  }
                  // A research shows its own progress. Loading a model keeps its bar
                  live={live?.research && live.stage !== "loading" ? null : live}
                  follows={!research || chat.length > 0}
                  lead={
                    research && (
                      <ResearchView
                        research={research}
                        running={Boolean(live?.research) || isWorking(research)}
                        step={live?.research ? live.label : undefined}
                        onContinue={() => void h.research.goOn("continue")}
                        onFinish={() => void h.research.goOn("finish")}
                        onCite={h.research.cite}
                        onNext={(question) => {
                          setAskNext(question);
                          h.newConversation();
                        }}
                      />
                    )
                  }
                  project={h.project}
                  canRewrite={mode !== "code" && !(research && live)}
                  actions={conversationActions}
                  skills={h.skills}
                  empty={
                    <Welcome
                      mode={mode}
                      project={h.project}
                      name={user?.greeting}
                      notes={h.notes}
                      missing={missing}
                      model={modelSentence(h, overview)}
                      firstSetup={
                        <FirstSetup
                          setup={setup}
                          onChoose={() => setPage("search")}
                          onKey={() => setDialog({ kind: "settings", section: "servers", withKey: true })}
                        />
                      }
                      onOpenProject={() => void openProject()}
                      onSetUp={() => openSettings("servers")}
                      onUseOwnEngine={canStepIn ? () => void h.useOwnEngine().catch((e) => h.setBanner(String(e?.message ?? e))) : undefined}
                      onShowNotes={() => openSettings("project")}
                    />
                  }
                />
              </ReaderContext.Provider>
            </ErrorBoundary>

            <VoiceBar voice={voice} busy={live !== null} />
            <Composer
              mode={mode}
              busy={live !== null}
              voice={{ active: voice.active, onToggle: voice.toggle }}
              placeholder={
                live?.research
                  ? "The research is running. Stop it to write a message."
                  : startsResearch
                  ? "What should I look into?"
                  : research
                  ? "Ask about this research"
                  : job?.status === "running" && live?.job
                  ? "The job is running. Pause it to write a message."
                  : mode === "code"
                  ? "Describe a task, or type / for commands and @ for files"
                  : `Message ${h.model?.display_name ?? (h.activeModelId ? modelName(h.activeModelId) : "your model")}`
              }
              modelMenu={
                <ModelMenu
                  models={h.models}
                  activeId={h.model?.model_id ?? h.activeModelId}
                  offline={h.modelsError !== null}
                  effort={h.effort}
                  keepThinking={h.model?.supports_preserve_thinking ? h.keepThinking : null}
                  onSelectModel={h.selectModel}
                  onSelectEffort={(level) => void h.setEffort(level)}
                  onSuggest={(signal) => h.suggestEffort(unsent.current.text, signal)}
                  onToggleKeepThinking={() => void h.updateSession({ preserve_thinking: !h.keepThinking })}
                  onManageModels={() => (h.provider === "openai_compat" ? openSettings("servers") : setPage("all"))}
                  onLoadSettings={setToLoad}
                  source={h.provider}
                  onSource={(id) => void h.changeProvider(id)}
                />
              }
              research={startsResearch ? { value: h.research.choices, onChange: h.research.setChoices } : undefined}
              webEnabled={h.web}
              shellEnabled={h.shell}
              terminalMode={h.terminalMode}
              canSeeImages={h.model?.supports_vision ?? null}
              onInspectFile={inspectFile}
              onProblem={h.setBanner}
              jobProblem={
                jobIsOpen ? "The job of this session is not done. Finish it, or remove its list under Tasks." : null
              }
              draft={draft}
              returned={returned}
              incomingFiles={incomingFiles}
              unsent={unsent}
              skills={h.skills}
              onFindSkill={h.findSkill}
              onFindFiles={h.findFiles}
              onToggleWeb={() => void h.updateSession({ web_enabled: !h.web })}
              onToggleShell={() => void h.updateSession({ shell_enabled: !h.shell })}
              onChangeTerminalMode={(next) => void h.updateSession({ terminal_mode: next })}
              onSend={(text, opts) => {
                const written = { ...unsent.current };
                const sent = opts.job ? makeJob(text) : startsResearch ? h.research.start(text, opts.files) : h.send(text, opts);
                void orBack(sent, written);
              }}
              onStop={() => void h.stop()}
              onSlash={runCommand}
            />
            {atStart && (
              <Ideas
                mode={mode}
                onIdea={(text) => setDraft({ id: Date.now(), text })}
                onDesigns={() => openSettings("design")}
              />
            )}
          </main>
      )}

      {artifact && !page && (
        <ArtifactPane
          artifact={artifact}
          onClose={() => setArtifact(null)}
          onSendError={(errText) =>
            void h.send(`The preview threw this error:\n\`\`\`text\n${errText}\n\`\`\`\nPlease fix it.`)
          }
        />
      )}

      {(panel || mode === "code") && !page && (
        <DetailsPanel
          h={h}
          tab={panel}
          onSelectTab={setPanel}
          onClose={() => setPanel(null)}
          onPreviewUrl={(url, title) => setArtifact({ title, lang: "html", code: "", url })}
          onChatLimit={() => openSettings("length")}
          onModelContext={loadOwnModel}
          onOpenFile={mode === "code" && h.project ? openCodeFile : undefined}
        />
      )}

      {spaceDialog.open && (
        <SpaceDialog
          h={h}
          space={spaceDialog.space}
          onClose={() => setSpaceDialog({ open: false, space: null })}
          onChanged={() => void refreshSpaces()}
          onStartChat={startChatInSpace}
        />
      )}

      {toLoad && h.client && (
        <LoadWindow
          client={h.client}
          modelId={toLoad}
          name={h.models.find((m) => m.model_id === toLoad)?.display_name ?? modelName(toLoad)}
          tuning={overview?.tuning.running}
          onClose={() => setToLoad(null)}
          onLoaded={() => {
            h.selectModel(toLoad);
            setToLoad(null);
            askEngine();
            void h.refreshModels();
          }}
        />
      )}

      <UpdateCover updates={updates} />
      {dialog?.kind === "palette" && <CommandPalette actions={actions} onClose={closeDialog} />}
      {dialog?.kind === "settings" && (
        <SettingsDialog
          h={h}
          updates={updates}
          section={dialog.section}
          withKey={dialog.withKey}
          onClose={closeDialog}
          onModelContext={
            loadOwnModel &&
            (() => {
              closeDialog();
              loadOwnModel();
            })
          }
          onEnginePage={() => {
            closeDialog();
            setPage("engine");
          }}
          onVoiceModels={() => {
            closeDialog();
            setPage("voice");
          }}
        />
      )}
      {dialog?.kind === "editor-project" && (
        <OpenProjectDialog onOpen={addEditorProject} onClose={closeDialog} />
      )}
      {dialog?.kind === "find-file" && h.client && (
        <Suspense fallback={null}>
          <FindFile
            client={h.client}
            project={editor.project}
            onClose={closeDialog}
            onOpen={(path) => {
              editor.open(path);
              if (isNarrow()) setSidebarOpen(false);
              editorScreen.current?.focus();
            }}
          />
        </Suspense>
      )}
      {windowClose.asked && (
        <CloseQuestion
          names={editor.allDocs.filter(isDirty).map((d) => docName(d.path))}
          onCancel={windowClose.cancel}
          onDrop={() => {
            editor.dropAll();
            void windowClose.closeWindow();
          }}
          onSave={() => {
            windowClose.cancel();
            void editor.saveAll().then((saved) => (saved ? windowClose.closeWindow() : setPage("editor")));
          }}
        />
      )}
      {dialog?.kind === "project" && (
        <OpenProjectDialog onOpen={h.openProject} onClose={closeDialog} />
      )}
      {h.checkpointPending && (
        <ConfirmDialog
          title="Start the next task fresh?"
          message="The model will no longer see this chat. It stays on your disk."
          confirmLabel="Start fresh"
          onConfirm={() => h.finishCheckpoint(true)}
          onCancel={() => h.finishCheckpoint(false)}
        />
      )}
      {confirmWorktreeDiscard && activeSession && (
        <ConfirmDialog
          title="Discard worktree"
          message="Discard this isolated worktree and its branch? Unmerged changes will be lost."
          confirmLabel="Discard"
          danger
          onConfirm={() => {
            setConfirmWorktreeDiscard(false);
            void h.client
              ?.worktreeDiscard(activeSession.id)
              .then(() => h.setBanner("Worktree discarded."))
              .catch((err) => h.setBanner(String(err?.message ?? err)));
          }}
          onCancel={() => setConfirmWorktreeDiscard(false)}
        />
      )}
    </div>
  );
}
