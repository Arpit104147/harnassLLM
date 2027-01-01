import type { components } from "./schema";
import { type AgentsMethods, buildAgentsMethods } from "./agents";
import { type MemoryNote, type V049Methods, buildV049Methods } from "./v049";

export type Schema = components["schemas"];
export type SessionInfo = Schema["SessionInfo"];
export type AnswerTiming = Schema["AnswerTiming"];
export type Attachment = Schema["Attachment"];
export type DocumentSource = Schema["DocumentSource"];
export type FileFacts = Schema["FileFacts"];
export type ChatSearchHit = Schema["ChatSearchHit"];
export type LoadedModelInfo = Schema["LoadedModelInfo"];
export type CloudService = components["schemas"]["CloudService"];
export type CloudSpending = components["schemas"]["CloudSpending"];
export type CloudUse = components["schemas"]["CloudUseNow"];
export type MapView = components["schemas"]["MapView"];
export type PreflightReport = Schema["PreflightReport"];
/** The server sends every field, though its description marks those with a standard as optional. */
type Complete<T> = T extends (infer U)[]
  ? Complete<U>[]
  : T extends object
    ? { [K in keyof T]-?: Complete<T[K]> }
    : T;
/** What one chat used and cost. Every number says where it comes from */
export type SessionAnalytics = Complete<Schema["SessionAnalytics"]>;
/** What a model asks for a million tokens. `cached` is null when reading again costs the same */
export type PaidPrice = Complete<Schema["ModelPrice"]>;
export type LibraryItem = Complete<Schema["LibraryItem"]>;
export type LibraryResponse = Complete<Schema["LibraryResponse"]>;
export type ThinkingControl = Complete<Schema["ThinkingControl"]>;
export type LoadSettings = Complete<Schema["LoadSettings"]>;
export type ModelSettings = Complete<Schema["ModelSettings"]>;
export type ModelSettingsResponse = Complete<Schema["ModelSettingsResponse"]>;
export type PlannedArgument = Schema["PlannedArgument"];
export type ArgumentOverride = Complete<Schema["ArgumentOverride"]>;
export type EngineOverview = Complete<Schema["EngineOverview"]>;
export type EngineStatus = Complete<Schema["EngineStatus"]>;
export type EnginesResponse = Schema["EnginesResponse"];
export type OfficialEngines = Complete<Schema["OfficialOverview"]>;
export type AppUpdate = Schema["AppUpdate"];
export type AppInstall = Schema["AppInstall"];
export type ProblemReport = Schema["ProblemReport"];
export type SetupStatus = Schema["SetupStatus"];
export type ReadChats = Schema["ReadChats"];
export type OfficialRow = Complete<Schema["OfficialRow"]>;
export type MemoryEstimate = Schema["MemoryEstimate"];
export type FoundModel = Complete<Schema["FoundModel"]>;
export type HubSearch = Complete<Schema["SearchResponse"]>;
export type SearchSort = Schema["SearchSort"];
export type ModelDetails = Complete<Schema["ModelDetails"]>;
export type DownloadOption = Complete<Schema["DownloadOption"]>;
export type ModelCard = Complete<Schema["ModelCard"]>;
export type ModelDownload = Complete<Schema["Download"]>;
export type ModelDownloads = Complete<Schema["DownloadsResponse"]>;
export type RolloverOutcome = Schema["RolloverOutcome"];
export type SnapshotEntry = Schema["SnapshotEntry"];
export type SkillDocument = Schema["SkillDocument"];
/** The parts of a skill that can be changed */
export type SkillParts = Schema["SaveSkillRequest"];
export type SkillTry = Schema["TrySkillsResponse"];
/** An effort that fits the text in the message box, and why. Empty when there is nothing to suggest */
export type EffortSuggestion = Schema["EffortSuggestion"];
export type McpServer = Complete<Schema["McpServerInfo"]>;
/** A big piece of work, split into tasks that the app gives to the model one by one */
export type Research = Complete<Schema["Research"]>;
export type ResearchPart = Research["parts"][number];
export type ResearchSource = Research["sources"][number];
export type WebChoice = Research["web"];
export type Depth = Research["depth"];
export type Job = Complete<Schema["Job"]>;
export type JobTask = Job["tasks"][number];
/** One sentence of the user's task, with its status and what showed it */
export type Requirement = Complete<Schema["Requirement"]>;
/** What the last run of mutation testing in a chat found */
export type SmallMistakes = Complete<Schema["SmallMistakes"]>;
/** What going back to before a task would do */
export type BackPreview = Schema["JobBackPreview"];
export type WentBack = Complete<Schema["WentBackResponse"]>;
export type ChangeMcpServer = Schema["ChangeServerRequest"];
export type StoredMessage = Schema["StoredMessage"];
export type StoredPermissionRule = Schema["StoredPermissionRule"];
export type WorklogResponse = Schema["WorklogResponse"];
export type TranscriptResponse = Schema["TranscriptResponse"];
export type ArchivesResponse = Schema["ArchivesResponse"];
export type GraphViewResponse = Schema["GraphViewResponse"];
export type ScratchListResponse = Schema["ScratchListResponse"];
export type TextSliceResponse = Schema["TextSliceResponse"];
export type TerminalExecResponse = Schema["TerminalExecResponse"];
export type ChatCommandResponse = Schema["ChatCommandResponse"];
export type RuntimeSettingsResponse = Schema["RuntimeSettingsResponse"];
export type UpdateSettingsRequest = Schema["UpdateSettingsRequest"];
/** What the hidden browser of a session did, for the Browser panel */
export type BrowserState = Complete<Schema["BrowserState"]>;
export type UpdateSessionRequest = Schema["UpdateSessionRequest"];
export type ProjectPromptsResponse = Schema["ProjectPromptsResponse"];
export type UpdateProjectPromptsRequest = Schema["UpdateProjectPromptsRequest"];
export type WorkspacesResponse = Schema["WorkspacesResponse"];
export type DeleteSessionResponse = Schema["DeleteSessionResponse"];
export type ProviderType = Schema["ProviderType"];
export type TerminalMode = Schema["TerminalMode"];
export type ReasoningMode = Schema["ReasoningMode"];
export type RolloverMode = Schema["RolloverMode"];
export type ApprovalScope = Schema["ApprovalScope"];

export interface PermissionPrompt {
  request_id: string;
  action: "fs_read" | "fs_edit" | "cmd_exec" | "network" | "mcp_tool";
  target: string;
  summary: string;
  diff_preview?: string | null;
  /** What a tool of another program gets */
  arguments?: Record<string, string>;
  risk_level: string;
}

export interface ContextBreakdown {
  system_tokens: number;
  tools_tokens: number;
  notes_tokens: number;
  skills_tokens: number;
  files_tokens: number;
  history_tokens: number;
  free_tokens: number;
}

export interface TelemetryEventData {
  provider: ProviderType;
  active_model_id: string;
  dialect: string;
  /** Missing until the chat was answered since it was opened */
  timing?: AnswerTiming;
  prompt_tokens: number;
  completion_tokens: number;
  thinking_tokens?: number;
  hot_tokens_estimate: number;
  soft_token_cap: number;
  engine_context_length: number | null;
  kv_cache_status: "Warm" | "Re-prefilled" | "Cold";
  reasoning_level?: string;
  /** What the app suggests for this message, why, and whether it chose by itself (Auto) */
  reasoning_suggested?: string;
  reasoning_why?: string;
  reasoning_auto?: boolean;
  preserve_thinking?: boolean;
  context_breakdown?: ContextBreakdown | null;
}

export interface ToolCallEventData {
  id: string;
  name: string;
  arguments: Record<string, unknown>;
  repaired?: boolean;
  repair_reason?: string | null;
}

export interface ToolResultEventData {
  tool_call_id: string;
  tool_name: string;
  ok: boolean;
  output: string;
  error?: string | null;
  exit_code?: number | null;
  scratch_path?: string | null;
  is_mutating?: boolean;
  /** What an edit changed */
  diff?: string;
  /** Pictures that the step took, such as a screenshot of the browser */
  attachments?: Attachment[];
}

export interface BackendConnection {
  url: string;
  token: string;
}

declare global {
  interface Window {
    __TAURI_INTERNALS__?: unknown;
    __HARNASS_CONN__?: BackendConnection;
  }
}

const SAVED_CONNECTION_KEY = "harnass_connection";

/**
 * Read the link that `harnassllm serve` prints. The password sits after the "#", so the
 * browser never sends it anywhere, and it leaves the address bar right away.
 */
function connectionFromLink(): BackendConnection | null {
  const params = new URLSearchParams(window.location.hash.slice(1));
  const token = params.get("token");
  const port = params.get("port") ?? "8765";
  if (token && /^\d{1,5}$/.test(port)) {
    const conn = { url: `http://127.0.0.1:${port}`, token };
    window.sessionStorage.setItem(SAVED_CONNECTION_KEY, JSON.stringify(conn));
    window.history.replaceState(null, "", window.location.pathname);
  }
  const saved = window.sessionStorage.getItem(SAVED_CONNECTION_KEY);
  return saved ? (JSON.parse(saved) as BackendConnection) : null;
}

export async function resolveBackendConnection(): Promise<BackendConnection> {
  if (window.__HARNASS_CONN__) {
    return window.__HARNASS_CONN__;
  }
  if (window.__TAURI_INTERNALS__) {
    // A failure here carries the reason the backend did not start, so it must reach the user
    const { invoke } = await import("@tauri-apps/api/core");
    return invoke<BackendConnection>("get_backend_connection");
  }
  const linked = connectionFromLink();
  if (linked) return linked;
  const envUrl = (import.meta.env?.VITE_DAEMON_URL as string | undefined) || "";
  const envTok = (import.meta.env?.VITE_DAEMON_TOKEN as string | undefined) || "";
  return {
    url: envUrl || "http://127.0.0.1:8765",
    token: envTok,
  };
}

/** Closes the app and starts it again. Only the app's own window can do that */
export async function restartApp(): Promise<void> {
  if (!window.__TAURI_INTERNALS__) throw new Error("This is not the app's own window.");
  const { invoke } = await import("@tauri-apps/api/core");
  await invoke("restart_app");
}

export async function pickWorkspaceViaDesktopDialog(): Promise<string | null> {
  if (!window.__TAURI_INTERNALS__) return null;
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<string | null>("pick_workspace_folder");
  } catch {
    return null;
  }
}

export type SseEvent =
  | {
      type: "status";
      data: {
        stage:
          | "preparing" | "prefill" | "thinking" | "responding" | "tools" | "approval"
          // In a long job, what the app does itself between the answers
          | "task_list" | "save_point" | "tests"
          | "research"
          // Mutation testing that the user has started, see `LiveTurn.mistakes`
          | "small_mistakes"
          // The service or the internet is not there right now, or the model sums up older messages first
          | "waiting";
        label: string;
        step?: number;
        prompt_tokens?: number;
        /** Empty for a service on the internet */
        kv_status?: string | null;
        model_id?: string;
        title?: string;
        expected_seconds?: number | null;
        user_message_id?: number;
      };
    }
  | { type: "model_loading"; data: { model: string; fraction: number | null } }
  | { type: "prompt_progress"; data: { fraction: number; seconds_left: number | null } }
  | { type: "thinking_delta"; data: { delta: string } }
  | { type: "content_delta"; data: { delta: string } }
  | { type: "content_recalled"; data: { text: string } }
  | { type: "files"; data: { attachments: Attachment[]; sources: DocumentSource[] } }
  /** What the app kept in its memory from the question or because of the answer, and pinned notes whose code changed */
  | { type: "memory"; data: { message_id: number; of: "question" | "answer"; notes: MemoryNote[] } }
  /** A step that is still being written: which tool, which file, and how many lines so far */
  | { type: "tool_writing"; data: { tool: string; target: string; lines: number } }
  | { type: "tool_call"; data: ToolCallEventData }
  | { type: "tool_result"; data: ToolResultEventData }
  | { type: "permission_request"; data: PermissionPrompt }
  | { type: "terminal_delta"; data: { delta: string } }
  | { type: "rollover"; data: RolloverOutcome }
  | { type: "tasks"; data: { items: string[] } }
  | { type: "skill_routed"; data: { name: string; reason: string; source: string } }
  | { type: "mistake_reflection"; data: { tool: string; error: string } }
  | { type: "doom_loop"; data: { message: string; recent_errors: string[] } }
  | { type: "worklog_appended"; data: { step_number: number; status: string } }
  | { type: "telemetry"; data: TelemetryEventData }
  | { type: "job"; data: Job }
  | { type: "research"; data: Research }
  | { type: "job_task"; data: { index: number; count: number; title: string; attempt: number } }
  | { type: "job_check"; data: { good: boolean; for_user: string; attempt: number } }
  | {
      type: "test_check";
      data: {
        good: boolean;
        /** Only for the project's own tests */
        outcome?: "passed" | "failed" | "failed_before" | "not_checked";
        for_user: string;
        detail?: string;
      };
    }
  /** The model went in circles, and the app helped it: with a report, or with a fresh start */
  | { type: "report"; data: { for_user: string; detail: string } }
  | { type: "verify_nudge"; data: { files: string[] } }
  | {
      type: "explore_step";
      data: {
        tool_call_id: string;
        question: string;
        step: number;
        reads: number;
        searches: number;
        maps: number;
        current_action: string;
        done: boolean;
        prompt_tokens?: number;
        completion_tokens?: number;
        thinking_tokens?: number;
      };
    }
  | {
      type: "done";
      data: {
        content?: string;
        thinking?: string;
        /** Why the app ended the answer: a word for programs, and a sentence for people */
        stopped_by?: "max_steps_per_turn" | "circling" | "doom_loop_breaker" | "only_thought" | "rules_left" | "repeats";
        message?: string;
        cut_off?: boolean;
        grounding?: ChatGroundingInfo;
      };
    }
  | { type: "aborted"; data: { reason: string } }
  /** `context_full`: the chat no longer fits into the model, and the user wants to choose how it gets shorter */
  | { type: "error"; data: { message: string; context_full?: boolean } };

export interface ChatGroundingInfo {
  status: "none" | "grounded" | "check_sources" | "stale_risk";
  calc_note?: string;
  unverified_urls?: string[];
  unverified_quotes?: number;
  verified_quotes?: number;
  freshness_nudge?: boolean;
  doc_miss?: boolean;
}

/**
 * Parse raw SSE chunks cleanly even when JSON lines span multiple network reads.
 */
export function parseSseBuffer(
  buffer: string,
): { events: SseEvent[]; rest: string } {
  const normalized = buffer.replace(/\r\n/g, "\n");
  const blocks = normalized.split("\n\n");
  const rest = blocks.pop() ?? "";
  const events: SseEvent[] = [];

  for (const block of blocks) {
    if (!block.trim()) continue;
    let eventName = "";
    const dataLines: string[] = [];
    for (const rawLine of block.split("\n")) {
      if (rawLine.startsWith("event:")) {
        eventName = rawLine.slice(6).trim();
      } else if (rawLine.startsWith("data:")) {
        dataLines.push(rawLine.slice(5).trim());
      }
    }
    if (!eventName || dataLines.length === 0) continue;
    try {
      const data = JSON.parse(dataLines.join("\n"));
      events.push({ type: eventName, data } as SseEvent);
    } catch {
      // Skip malformed partial frame defensively
    }
  }
  return { events, rest };
}

/** The server does not take this page's password: it has none, or one of an earlier start */
const NO_PASSWORD =
  "This page does not have the password. Open the link that harnassllm serve printed in the " +
  "terminal. It starts with http://127.0.0.1:5173/#token= and the password in it is new on " +
  "every start.";

function notRunning(): string {
  return window.__TAURI_INTERNALS__
    ? "The harnassLLM server does not answer. Close the app and open it again."
    : "The harnassLLM server is not running. Start it in a terminal with: harnassllm serve. " +
        "Then open the link that it prints.";
}

/** The server refused something, with a sentence for the user. */
export class Refused extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

/** Pick the sentence meant for people out of an error response. */
function readableError(status: number, body: string): string {
  if (status === 401) return NO_PASSWORD;
  try {
    const detail = JSON.parse(body)?.detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      return detail.map((d) => `${d.loc?.at(-1) ?? "Value"}: ${d.msg}`).join(". ");
    }
  } catch {
    // Not JSON: show the text itself
  }
  return body.slice(0, 300) || `The backend answered with error ${status}.`;
}

export interface HarnassClient extends V049Methods, AgentsMethods {}
export class HarnassClient {
  constructor(private conn: BackendConnection) {
    const uploadRaw = async <T>(path: string, file: File): Promise<T> =>
      this.req<T>(path, {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body: file,
      });
    Object.assign(
      this,
      buildV049Methods(
        (path, init) => this.req(path, init),
        uploadRaw,
      ),
      buildAgentsMethods((path, init) => this.req(path, init)),
    );
  }

  get baseUrl(): string {
    return this.conn.url.replace(/\/$/, "");
  }

  private headers(extra?: Record<string, string>): Record<string, string> {
    const out: Record<string, string> = {
      "Content-Type": "application/json",
      ...extra,
    };
    if (this.conn.token) {
      out["Authorization"] = `Bearer ${this.conn.token}`;
    }
    return out;
  }

  private async call(path: string, init: RequestInit): Promise<Response> {
    try {
      return await fetch(`${this.baseUrl}${path}`, init);
    } catch (err) {
      // The browser only says "Failed to fetch" when nothing listens there
      if (err instanceof TypeError) throw new Error(notRunning());
      throw err;
    }
  }

  private async fetchRaw(path: string, init?: RequestInit): Promise<Response> {
    const resp = await this.call(path, {
      ...init,
      headers: this.headers(init?.headers as Record<string, string> | undefined),
    });
    if (!resp.ok) throw new Refused(readableError(resp.status, await resp.text()), resp.status);
    return resp;
  }

  private async req<T>(path: string, init?: RequestInit): Promise<T> {
    return (await (await this.fetchRaw(path, init)).json()) as T;
  }

  /** Store a file for the next message of a chat. */
  async addAttachment(sessionId: string, file: File, use = ""): Promise<Attachment> {
    const query = new URLSearchParams({ name: file.name, ...(use && { use }) });
    return this.req<Attachment>(`/sessions/${sessionId}/attachments?${query}`, {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: file,
    });
  }

  /** How large a file is and whether a model with this context can take it whole. Nothing is kept. */
  async inspectFile(file: File, context?: number): Promise<FileFacts> {
    const query = new URLSearchParams({ name: file.name, ...(context && { context: String(context) }) });
    return this.req<FileFacts>(`/documents/inspect?${query}`, {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: file,
    });
  }

  async readAttachment(sessionId: string, id: string): Promise<Blob> {
    return (await this.fetchRaw(`/sessions/${sessionId}/attachments/${id}`)).blob();
  }

  /** The line for speaking and listening: one event per line, as long as it is open. */
  async openVoiceLine(signal: AbortSignal): Promise<ReadableStream<Uint8Array>> {
    const { body } = await this.fetchRaw("/voice/line", { method: "POST", signal });
    if (!body) throw new Error("This window cannot read the line for voice.");
    return body;
  }

  /** Sound from the microphone of the window. */
  async soundForVoice(line: string, pcm: ArrayBuffer): Promise<void> {
    await this.fetchRaw(`/voice/line/${line}/sound`, {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: pcm,
    });
  }

  /** Remove a user message and everything after it. */
  async rewind(sessionId: string, messageId: number): Promise<void> {
    await this.req(`/sessions/${sessionId}/rewind`, {
      method: "POST",
      body: JSON.stringify({ message_id: messageId }),
    });
  }

  /** Branch a chat from a non-archived message into a new session. */
  async forkSession(sessionId: string, messageId: number, title = ""): Promise<SessionInfo> {
    return this.send<SessionInfo>("POST", `/sessions/${sessionId}/fork`, {
      message_id: messageId,
      title,
    });
  }

  async searchChats(query: string): Promise<ChatSearchHit[]> {
    return this.req<ChatSearchHit[]>(`/search?${new URLSearchParams({ q: query })}`);
  }

  // ---------------------------------------------------------------- built-in engine

  engineOverview() {
    return this.req<EngineOverview>("/engine");
  }

  /** With `force`, even a model that does not fit into the free memory */
  /** `settings` hold for this load only and are not saved */
  loadIntoEngine(modelId: string, force = false, settings?: LoadSettings) {
    return this.send<EngineStatus>("POST", "/engine/load", { model_id: modelId, force, settings });
  }

  unloadEngine() {
    return this.req<EngineStatus>("/engine/unload", { method: "POST" });
  }

  /** Look for the fastest settings of a model. Progress is in the engine overview */
  startTuning(modelId: string) {
    return this.send<unknown>("POST", "/engine/tune", { model_id: modelId });
  }

  stopTuning() {
    return this.req<unknown>("/engine/tune", { method: "DELETE" });
  }

  listEngines() {
    return this.req<EnginesResponse>("/engine/engines");
  }

  readChats() {
    return this.req<ReadChats>("/engine/read-chats");
  }

  deleteReadChats() {
    return this.req<ReadChats>("/engine/read-chats", { method: "DELETE" });
  }

  /** Whether there is a newer version of the app. `again` is the user asking */
  appUpdate(again = false) {
    return this.req<AppUpdate>(`/app/update${again ? "?refresh=true" : ""}`);
  }

  /** How far the first setup with one button is */
  setupStatus() {
    return this.req<SetupStatus>("/setup");
  }

  startSetup() {
    return this.req<SetupStatus>("/setup", { method: "POST" });
  }

  stopSetup() {
    return this.req<SetupStatus>("/setup", { method: "DELETE" });
  }

  /** The text for reporting a problem. `inWindow` are the mistakes that this page noticed */
  problemReport(inWindow: string[]) {
    return this.req<ProblemReport>("/app/report", { method: "POST", body: JSON.stringify({ in_window: inWindow }) });
  }

  /** How far getting the new version of the app is */
  appInstall() {
    return this.req<AppInstall>("/app/install");
  }

  downloadApp() {
    return this.req<AppInstall>("/app/install/download", { method: "POST" });
  }

  /** Puts the downloaded version in the place of this one */
  installApp() {
    return this.req<AppInstall>("/app/install", { method: "POST" });
  }

  cancelAppInstall() {
    return this.req<AppInstall>("/app/install", { method: "DELETE" });
  }

  /** The official llama.cpp builds. `again` asks GitHub even if it was asked today */
  officialEngines(again = false) {
    return this.req<OfficialEngines>(`/engine/official${again ? "?refresh=true" : ""}`);
  }

  downloadEngine(build: string) {
    return this.req<EngineOverview["download"]>(`/engine/download?build=${encodeURIComponent(build)}`, {
      method: "POST",
    });
  }

  goBackEngine(build: string) {
    return this.req<OfficialEngines>(`/engine/official/back?build=${encodeURIComponent(build)}`, { method: "POST" });
  }

  removeEngine(build: string) {
    return this.req<OfficialEngines>(`/engine/official?build=${encodeURIComponent(build)}`, { method: "DELETE" });
  }

  library(refresh = false) {
    return this.req<LibraryResponse>(`/library${refresh ? "?refresh=true" : ""}`);
  }

  private forModel(path: string, modelId: string): string {
    return `${path}?${new URLSearchParams({ model_id: modelId })}`;
  }

  modelSettings(modelId: string) {
    return this.req<ModelSettingsResponse>(this.forModel("/library/settings", modelId));
  }

  saveModelSettings(modelId: string, body: ModelSettings) {
    return this.send<ModelSettingsResponse>("PUT", this.forModel("/library/settings", modelId), body);
  }

  /** What settings would do, without saving them */
  previewModelSettings(modelId: string, body: ModelSettings) {
    return this.send<ModelSettingsResponse>("POST", this.forModel("/library/preview", modelId), body);
  }

  estimateMemory(modelId: string, body: LoadSettings) {
    return this.send<MemoryEstimate>("POST", this.forModel("/library/estimate", modelId), body);
  }

  async chatTemplate(modelId: string): Promise<string> {
    const found = await this.req<Schema["TemplateResponse"]>(this.forModel("/library/template", modelId));
    return found.template;
  }

  readArguments(modelId: string, text: string) {
    return this.send<ArgumentOverride[]>("POST", "/engine/arguments", { model_id: modelId, text });
  }

  // ---------------------------------------------------------------- finding and downloading models

  /** Ask Hugging Face for models. Without words, the ones that are popular at the moment */
  searchHub(query: { words: string; sort: SearchSort; fits: boolean }, cursor = "") {
    const q = new URLSearchParams({ ...query, fits: String(query.fits), cursor });
    return this.req<HubSearch>(`/hub/search?${q}`);
  }

  hubModel(repo: string) {
    return this.req<ModelDetails>(`/hub/model?repo=${encodeURIComponent(repo)}`);
  }

  hubCard(repo: string) {
    return this.req<ModelCard>(`/hub/card?repo=${encodeURIComponent(repo)}`);
  }

  modelDownloads() {
    return this.req<ModelDownloads>("/downloads");
  }

  startModelDownload(repo: string, option: string) {
    return this.send<ModelDownloads>("POST", "/downloads", { repo, option });
  }

  pauseModelDownload(id: string) {
    return this.req<ModelDownloads>(`/downloads/${id}/pause`, { method: "POST" });
  }

  continueModelDownload(id: string) {
    return this.req<ModelDownloads>(`/downloads/${id}/continue`, { method: "POST" });
  }

  /** Take it off the list. An unfinished download is cancelled and its files are deleted */
  removeModelDownload(id: string) {
    return this.req<ModelDownloads>(`/downloads/${id}`, { method: "DELETE" });
  }

  private send<T>(method: string, path: string, body: unknown): Promise<T> {
    return this.req<T>(path, { method, body: JSON.stringify(body) });
  }

  health() {
    return this.req<Schema["HealthResponse"]>("/health");
  }

  listModels(provider: ProviderType) {
    return this.req<LoadedModelInfo[]>(
      `/models?provider=${encodeURIComponent(provider)}`,
    );
  }

  /** Services on the internet that can be connected with a key */
  cloudServices() {
    return this.req<CloudService[]>("/cloud");
  }

  /** Tries the key at that service and nowhere else, and keeps it if it works */
  connectCloud(id: string, key: string) {
    return this.req<CloudService>(`/cloud/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify({ key }) });
  }

  /** What the services have cost in one chat, today and this month */
  cloudUse(sessionId?: string) {
    return this.req<CloudUse>(`/cloud/use${sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : ""}`);
  }

  /** What one chat used and cost. With a price, also what the same tokens would cost at it */
  usage(sessionId: string, price: PaidPrice | null = null) {
    return this.req<SessionAnalytics>(this.usagePath(sessionId, "json", price));
  }

  /** The same as the text of a JSON or CSV file */
  async usageExport(sessionId: string, format: "json" | "csv", price: PaidPrice | null = null): Promise<string> {
    return (await this.fetchRaw(this.usagePath(sessionId, format, price))).text();
  }

  private usagePath(sessionId: string, format: string, price: PaidPrice | null): string {
    const query = new URLSearchParams({ format });
    if (price) {
      query.set("paid_read", String(price.read));
      query.set("paid_write", String(price.write));
      if (price.cached !== null) query.set("paid_cached", String(price.cached));
      query.set("paid_currency", price.currency);
    }
    return `/sessions/${encodeURIComponent(sessionId)}/analytics?${query}`;
  }

  removeCloud(id: string) {
    return this.req<CloudService>(`/cloud/${encodeURIComponent(id)}`, { method: "DELETE" });
  }

  loadModel(provider: ProviderType, modelId: string, contextLength = 24576) {
    return this.req<LoadedModelInfo[]>("/models/load", {
      method: "POST",
      body: JSON.stringify({
        provider,
        model_id: modelId,
        context_length: contextLength,
      }),
    });
  }

  preflight(provider: ProviderType, modelId: string) {
    return this.req<PreflightReport>("/preflight", {
      method: "POST",
      body: JSON.stringify({ provider, model_id: modelId }),
    });
  }

  listSessions(workspaceRoot?: string) {
    const q = workspaceRoot
      ? `?workspace_root=${encodeURIComponent(workspaceRoot)}`
      : "";
    return this.req<SessionInfo[]>(`/sessions${q}`);
  }

  createSession(body: Schema["CreateSessionRequest"]) {
    return this.req<SessionInfo>("/sessions", {
      method: "POST",
      body: JSON.stringify(body),
    });
  }

  deleteSession(sessionId: string) {
    return this.req<DeleteSessionResponse>(`/sessions/${sessionId}`, {
      method: "DELETE",
    });
  }

  listWorkspaces() {
    return this.req<WorkspacesResponse>("/workspaces");
  }

  addWorkspace(workspaceRoot: string) {
    return this.req<WorkspacesResponse>("/workspaces", {
      method: "POST",
      body: JSON.stringify({ workspace_root: workspaceRoot }),
    });
  }

  removeWorkspace(workspaceRoot: string, deleteSessions = true) {
    return this.req<WorkspacesResponse>(
      `/workspaces?workspace_root=${encodeURIComponent(workspaceRoot)}&delete_sessions=${deleteSessions ? "true" : "false"}`,
      { method: "DELETE" },
    );
  }

  updateSession(sessionId: string, body: Schema["UpdateSessionRequest"]) {
    return this.req<SessionInfo>(`/sessions/${sessionId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    });
  }

  getTranscript(sessionId: string) {
    return this.req<TranscriptResponse>(`/sessions/${sessionId}/transcript`);
  }

  getWorklog(sessionId: string) {
    return this.req<WorklogResponse>(`/sessions/${sessionId}/worklog`);
  }

  getArchives(sessionId: string) {
    return this.req<ArchivesResponse>(`/sessions/${sessionId}/archives`);
  }

  readArchiveSlice(sessionId: string, chunkName: string, startLine = 1) {
    return this.req<TextSliceResponse>(
      `/sessions/${sessionId}/archives/read?chunk_name=${encodeURIComponent(chunkName)}&start_line=${startLine}`,
    );
  }

  listScratch(sessionId: string) {
    return this.req<ScratchListResponse>(`/sessions/${sessionId}/scratch`);
  }

  readScratchSlice(sessionId: string, name: string, startLine = 1) {
    return this.req<TextSliceResponse>(
      `/sessions/${sessionId}/scratch/read?name=${encodeURIComponent(name)}&start_line=${startLine}`,
    );
  }

  getGraph(sessionId: string) {
    return this.req<GraphViewResponse>(`/sessions/${sessionId}/graph`);
  }

  refreshGraph(sessionId: string) {
    return this.req<Schema["GraphBuildResult"]>(
      `/sessions/${sessionId}/graph/refresh`,
      { method: "POST" },
    );
  }

  browserState(sessionId: string) {
    return this.req<BrowserState>(`/sessions/${sessionId}/browser`);
  }

  closeBrowser(sessionId: string) {
    return this.req<BrowserState>(`/sessions/${sessionId}/browser/close`, { method: "POST" });
  }

  listSnapshots(sessionId: string) {
    return this.req<SnapshotEntry[]>(`/sessions/${sessionId}/snapshots`);
  }

  restoreSnapshot(sessionId: string, stepId: number) {
    return this.req<SnapshotEntry>(
      `/sessions/${sessionId}/snapshots/${stepId}/restore`,
      { method: "POST" },
    );
  }

  resolvePermission(
    sessionId: string,
    requestId: string,
    scope: ApprovalScope,
    note?: string,
  ) {
    return this.req<{ resolved: boolean; allowed: boolean; scope: string }>(
      `/sessions/${sessionId}/permissions/${requestId}`,
      {
        method: "POST",
        body: JSON.stringify({ scope, note: note || null }),
      },
    );
  }

  listPermissionRules() {
    return this.req<StoredPermissionRule[]>("/permissions/rules");
  }

  deletePermissionRule(ruleId: number) {
    return this.req<{ deleted: boolean; id: number }>(
      `/permissions/rules/${ruleId}`,
      { method: "DELETE" },
    );
  }

  // Each of these returns all servers as they are afterwards

  private mcp(method: string, path = "", body?: object) {
    return this.req<McpServer[]>(`/mcp/servers${path}`, { method, body: body && JSON.stringify(body) });
  }

  listMcpServers() {
    return this.mcp("GET");
  }

  addMcpServers(text: string) {
    return this.mcp("POST", "", { text });
  }

  changeMcpServer(name: string, parts: ChangeMcpServer) {
    return this.mcp("PUT", `/${encodeURIComponent(name)}`, parts);
  }

  removeMcpServer(name: string) {
    return this.mcp("DELETE", `/${encodeURIComponent(name)}`);
  }

  switchMcpServer(name: string, enabled: boolean) {
    return this.mcp("PUT", `/${encodeURIComponent(name)}/enabled`, { enabled });
  }

  restartMcpServer(name: string) {
    return this.mcp("POST", `/${encodeURIComponent(name)}/restart`);
  }

  tickMcpTools(name: string, tools: string[]) {
    return this.mcp("PUT", `/${encodeURIComponent(name)}/tools`, { tools });
  }

  private skillUrl(path: string, workspaceRoot?: string) {
    return `/skills${path}${workspaceRoot ? `?workspace_root=${encodeURIComponent(workspaceRoot)}` : ""}`;
  }

  listSkills(workspaceRoot?: string) {
    return this.req<SkillDocument[]>(this.skillUrl("", workspaceRoot));
  }

  /** Which skill a message would get. Nothing is sent to a model. */
  /** The rules that every model gets, in every mode */
  constitution() {
    return this.req<{ text: string; tokens: number }>("/skills/constitution");
  }

  /** How much thinking fits a text that was not sent yet. Nothing is sent to a model. */
  suggestEffort(
    text: string,
    about: { provider: ProviderType; modelId: string; sessionId?: string; contextLength?: number },
    signal?: AbortSignal,
  ) {
    return this.req<EffortSuggestion>("/effort/suggest", {
      method: "POST",
      signal,
      body: JSON.stringify({
        text: text.slice(0, 20_000),
        provider: about.provider,
        model_id: about.modelId,
        session_id: about.sessionId,
        context_length: about.contextLength,
      }),
    });
  }

  trySkills(
    text: string,
    where: { sessionId?: string; chatOnly: boolean; web: boolean; workspaceRoot?: string },
    signal?: AbortSignal,
  ) {
    return this.req<SkillTry>(this.skillUrl("/try", where.workspaceRoot), {
      method: "POST",
      signal,
      body: JSON.stringify({
        text,
        session_id: where.sessionId,
        chat_only: where.chatOnly,
        web_enabled: where.web,
      }),
    });
  }

  saveSkill(name: string, parts: SkillParts, workspaceRoot?: string) {
    return this.req<SkillDocument>(this.skillUrl(`/${encodeURIComponent(name)}`, workspaceRoot), {
      method: "PUT",
      body: JSON.stringify(parts),
    });
  }

  deleteSkill(name: string, workspaceRoot?: string) {
    return this.req<{ deleted: boolean }>(
      this.skillUrl(`/${encodeURIComponent(name)}`, workspaceRoot),
      { method: "DELETE" },
    );
  }

  switchSkill(name: string, enabled: boolean) {
    return this.req<{ enabled: boolean }>(this.skillUrl(`/${encodeURIComponent(name)}/enabled`), {
      method: "PUT",
      body: JSON.stringify({ enabled }),
    });
  }

  importSkill(path: string) {
    return this.req<SkillDocument>(this.skillUrl("/import"), {
      method: "POST",
      body: JSON.stringify({ path }),
    });
  }

  /** Let the model write a skill from a session. `onText` gets everything written so far. */
  async draftSkill(sessionId: string, onText: (text: string) => void, signal: AbortSignal) {
    const res = await this.fetchRaw(`/sessions/${sessionId}/skill-draft`, { method: "POST", signal });
    const reader = res.body?.getReader();
    const decoder = new TextDecoder();
    let text = "";
    while (reader) {
      const { done, value } = await reader.read();
      if (done) break;
      text += decoder.decode(value, { stream: true });
      onText(text);
    }
    return text;
  }

  checkpoint(sessionId: string, note = "", context_length?: number) {
    return this.req<RolloverOutcome>(`/sessions/${sessionId}/checkpoint`, {
      method: "POST",
      body: JSON.stringify({ note, context_length }),
    });
  }

  archive(
    sessionId: string,
    opts?: Schema["ArchiveRequest"],
  ) {
    return this.req<RolloverOutcome>(`/sessions/${sessionId}/archive`, {
      method: "POST",
      body: JSON.stringify(opts ?? {}),
    });
  }

  compress(
    sessionId: string,
    opts?: number | Schema["CompressRequest"],
    signal?: AbortSignal,
  ) {
    const body =
      typeof opts === "number"
        ? { keep_recent_turns: opts }
        : (opts ?? {});
    return this.req<RolloverOutcome>(`/sessions/${sessionId}/compress`, {
      method: "POST",
      body: JSON.stringify(body),
      signal,
    });
  }

  clearCompressedSummary(sessionId: string) {
    return this.req<Schema["ArchivesResponse"]>(
      `/sessions/${sessionId}/compressed-summary`,
      { method: "DELETE" },
    );
  }

  abortSession(sessionId: string) {
    return this.req<{ session_id: string; aborted: boolean }>(
      `/sessions/${sessionId}/abort`,
      { method: "POST" },
    );
  }

  listWorkspaceFiles(workspaceRoot?: string, q = "") {
    const params = new URLSearchParams();
    if (workspaceRoot) params.set("workspace_root", workspaceRoot);
    if (q) params.set("q", q);
    return this.req<Schema["WorkspaceFilesResponse"]>(
      `/workspace/files?${params.toString()}`,
    );
  }

  // ------------------------------------------------- the files of the editor
  private files<T>(route: string, method: string, body: object) {
    return this.req<T>(`/files/${route}`, { method, body: JSON.stringify(body) });
  }

  listFolder(workspaceRoot: string, path: string, hidden: boolean) {
    const query = new URLSearchParams({ workspace_root: workspaceRoot, path, hidden: String(hidden) });
    return this.req<Schema["FolderResponse"]>(`/files/folder?${query}`);
  }

  readFile(workspaceRoot: string, path: string) {
    const query = new URLSearchParams({ workspace_root: workspaceRoot, path });
    return this.req<Schema["FileResponseModel"]>(`/files/read?${query}`);
  }

  async readPicture(workspaceRoot: string, path: string): Promise<Blob> {
    const query = new URLSearchParams({ workspace_root: workspaceRoot, path });
    return (await this.fetchRaw(`/files/raw?${query}`)).blob();
  }

  async fileVersions(workspaceRoot: string, paths: string[]) {
    const body = { workspace_root: workspaceRoot, paths };
    return (await this.files<Schema["VersionsResponse"]>("versions", "POST", body)).versions;
  }

  saveFile(body: Schema["SaveRequest"]) {
    return this.files<Schema["SaveResponse"]>("save", "PUT", body);
  }

  newFile(workspaceRoot: string, path: string, folder: boolean) {
    return this.files<Schema["FileEntry"]>("new", "POST", { workspace_root: workspaceRoot, path, folder });
  }

  renameFile(workspaceRoot: string, path: string, newPath: string) {
    const body = { workspace_root: workspaceRoot, path, new_path: newPath };
    return this.files<Schema["FileEntry"]>("rename", "POST", body);
  }

  deleteInfo(workspaceRoot: string, path: string) {
    const body = { workspace_root: workspaceRoot, path };
    return this.files<Schema["DeleteInfoResponse"]>("delete-info", "POST", body);
  }

  async deleteFile(workspaceRoot: string, path: string, files: number, permanent: boolean) {
    const body = { workspace_root: workspaceRoot, path, files, permanent };
    await this.fetchRaw("/files/delete", { method: "POST", body: JSON.stringify(body) });
  }

  execTerminal(sessionId: string, command: string, cwd?: string) {
    return this.req<TerminalExecResponse>(
      `/sessions/${sessionId}/terminal/exec`,
      {
        method: "POST",
        body: JSON.stringify({ command, cwd: cwd ?? null, timeout_s: 30 }),
      },
    );
  }

  runChatCommand(sessionId: string, command: string, confirmed = false) {
    return this.req<ChatCommandResponse>(`/sessions/${sessionId}/command`, {
      method: "POST",
      body: JSON.stringify({ command, confirmed, timeout_s: 120 }),
    });
  }

  getSettings() {
    return this.req<RuntimeSettingsResponse>("/settings");
  }

  updateSettings(body: UpdateSettingsRequest) {
    return this.req<RuntimeSettingsResponse>("/settings", {
      method: "PATCH",
      body: JSON.stringify(body),
    });
  }

  getProjectPrompts(workspaceRoot?: string) {
    const q = workspaceRoot
      ? `?workspace_root=${encodeURIComponent(workspaceRoot)}`
      : "";
    return this.req<ProjectPromptsResponse>(`/workspace/prompts${q}`);
  }

  updateProjectPrompts(body: UpdateProjectPromptsRequest) {
    return this.req<ProjectPromptsResponse>("/workspace/prompts", {
      method: "PUT",
      body: JSON.stringify(body),
    });
  }

  streamChat(
    sessionId: string,
    body: Schema["ChatTurnRequest"],
    onEvent: (ev: SseEvent) => void,
    signal: AbortSignal,
  ) {
    return this.follow(`/sessions/${sessionId}/chat`, body, onEvent, signal);
  }

  getJob(sessionId: string) {
    return this.req<Job | null>(`/sessions/${sessionId}/job`);
  }

  getRequirements(sessionId: string) {
    return this.req<{ items: Requirement[] }>(`/sessions/${sessionId}/requirements`);
  }

  /** What the last run of mutation testing found in this chat, or null */
  getSmallMistakes(sessionId: string) {
    return this.req<SmallMistakes | null>(`/sessions/${sessionId}/small-mistakes`);
  }

  /** Try small mistakes in the code that the chat has changed, in a copy, to see whether the tests notice them. */
  trySmallMistakes(sessionId: string, onEvent: (ev: SseEvent) => void, signal: AbortSignal) {
    return this.follow(`/sessions/${sessionId}/small-mistakes`, {}, onEvent, signal);
  }

  /** Let the model look at the project and write the task list. */
  makeJob(
    sessionId: string,
    body: Schema["NewJobRequest"],
    onEvent: (ev: SseEvent) => void,
    signal: AbortSignal,
  ) {
    return this.follow(`/sessions/${sessionId}/job`, body, onEvent, signal);
  }

  /** Work through the tasks that are open, or try a failed one again. */
  runJob(
    sessionId: string,
    body: Schema["RunJobRequest"],
    onEvent: (ev: SseEvent) => void,
    signal: AbortSignal,
  ) {
    return this.follow(`/sessions/${sessionId}/job/run`, body, onEvent, signal);
  }

  getResearch(sessionId: string) {
    return this.req<Research | null>(`/sessions/${sessionId}/research`);
  }

  getCitations(sessionId: string, format: "bibtex" | "text") {
    return this.req<{ text: string }>(`/sessions/${sessionId}/research/citations?format=${format}`);
  }

  /** Split a question into parts, find out about each and write the report. */
  startResearch(
    sessionId: string,
    body: Schema["NewResearchRequest"],
    onEvent: (ev: SseEvent) => void,
    signal: AbortSignal,
  ) {
    return this.follow(`/sessions/${sessionId}/research`, body, onEvent, signal);
  }

  /** Go on after a stop, or finish with the parts that are done. */
  resumeResearch(
    sessionId: string,
    how: "continue" | "finish",
    body: Schema["GoOnRequest"],
    onEvent: (ev: SseEvent) => void,
    signal: AbortSignal,
  ) {
    return this.follow(`/sessions/${sessionId}/research/${how}`, body, onEvent, signal);
  }

  changeJob(sessionId: string, body: Schema["ChangeJobRequest"]) {
    return this.send<Job>("PUT", `/sessions/${sessionId}/job`, body);
  }

  skipJobTask(sessionId: string, taskId: string) {
    return this.send<Job>("POST", `/sessions/${sessionId}/job/tasks/${taskId}/skip`, {});
  }

  /** What going back to before a task would do. Changes nothing. */
  previewJobBack(sessionId: string, taskId: string) {
    return this.req<BackPreview>(`/sessions/${sessionId}/job/tasks/${taskId}/back`);
  }

  goBackInJob(sessionId: string, taskId: string) {
    return this.send<WentBack>("POST", `/sessions/${sessionId}/job/tasks/${taskId}/back`, {});
  }

  undoJobBack(sessionId: string) {
    return this.send<WentBack>("POST", `/sessions/${sessionId}/job/undo`, {});
  }

  async deleteJob(sessionId: string): Promise<void> {
    await this.fetchRaw(`/sessions/${sessionId}/job`, { method: "DELETE" });
  }

  /** Start an answer and pass on its events until the server closes the stream. */
  private async follow(
    path: string,
    body: unknown,
    onEvent: (ev: SseEvent) => void,
    signal: AbortSignal,
  ): Promise<void> {
    const resp = await this.call(path, {
      method: "POST",
      headers: this.headers(),
      body: JSON.stringify(body),
      signal,
    });
    if (!resp.ok || !resp.body) {
      throw new Error(readableError(resp.status, await resp.text()));
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const parsed = parseSseBuffer(buf);
      buf = parsed.rest;
      for (const ev of parsed.events) {
        onEvent(ev);
      }
    }
    if (buf.trim()) {
      const parsed = parseSseBuffer(buf + "\n\n");
      for (const ev of parsed.events) {
        onEvent(ev);
      }
    }
  }
}
