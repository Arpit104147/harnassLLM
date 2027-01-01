import type { components } from "./schema";
/** Typed API types and helper methods for v0.4.9 features. */

export type MemoryCategory =
  | "preference"
  | "fact"
  | "setup"
  | "decision"
  // 0.9.4: about one project's code, linked to its files
  | "architecture"
  | "convention"
  | "dependency"
  | "symbol"
  | "api"
  | "schema"
  | "bug";

export interface MemoryEntry {
  id: number;
  scope: string;
  category: MemoryCategory;
  content: string;
  source_session_id: string;
  pinned: boolean;
  created_at: string;
  updated_at: string;
  /** Project files the memory is about, the code names in it, and the hash of each file when it was true */
  files?: string[];
  symbols?: string[];
  file_hashes?: Record<string, string>;
  /** The code it is about changed or is gone: given to the model only when it fits well, with a mark */
  stale?: boolean;
  /** "model" when a model wrote the text */
  author?: string;
}

/** What the chat says about the memory below a message, and what the user can do about it there */
export type MemoryNote = components["schemas"]["MemoryNote"];
export type MemoryAnswer = components["schemas"]["MemoryAnswer"];
export type MemoryDeed = components["schemas"]["MemoryNoteAnswer"]["do"];

export interface ChatSpace {
  id: string;
  name: string;
  description: string;
  instructions: string;
  doc_count: number;
  created_at: string;
  updated_at: string;
}

export interface SpaceDocument {
  id: string;
  space_id: string;
  filename: string;
  kind: string;
  mime: string;
  size: number;
  path: string;
  pages: number;
  tokens: number;
  ocr: string;
  created_at: string;
}

export interface GitFileStatus {
  path: string;
  status: string;
  staged: boolean;
  unstaged: boolean;
  untracked: boolean;
}

export interface GitStatusResponse {
  is_repo: boolean;
  root: string;
  branch: string;
  upstream: string;
  ahead: number;
  behind: number;
  files: GitFileStatus[];
}

export interface GitBranchInfo {
  name: string;
  current: boolean;
  commit: string;
}

export interface GitLogEntry {
  hash: string;
  short_hash: string;
  author: string;
  date: string;
  subject: string;
}

export interface DevServerInfo {
  id: string;
  session_id: string;
  command: string;
  cwd: string;
  pid: number;
  running: boolean;
  exit_code: number | null;
  url: string;
  port: number | null;
  /** Another program answers there, so no page of the chat may reach it */
  port_taken?: boolean;
  started_at: number;
  log_lines: number;
}

export interface InspectResult {
  ok: boolean;
  url: string;
  tier: string;
  status_code: number | null;
  title: string;
  summary: string;
  console_errors: string[];
  console_warnings: string[];
  failed_assets: string[];
  screenshot_id: string;
  error: string;
}

export type VoiceOverview = components["schemas"]["VoiceOverview"];
export type VoiceEngine = components["schemas"]["VoiceEngine"];
export type VoiceModelRow = components["schemas"]["ModelRow"];
export type VoiceEngineChange = components["schemas"]["EngineChange"];
export type VoiceCommand = Partial<components["schemas"]["LineCommand"]> & Pick<components["schemas"]["LineCommand"], "type">;
export type VoiceTry = Partial<components["schemas"]["TryVoice"]>;

export interface V049Methods {
  // Memory
  listMemories: (q?: string) => Promise<MemoryEntry[]>;
  listStaleMemories: () => Promise<MemoryEntry[]>;
  createMemory: (body: { content: string; category?: MemoryCategory; scope?: string; pinned?: boolean }) => Promise<MemoryEntry>;
  updateMemory: (
    id: number,
    body: { content?: string; category?: MemoryCategory; pinned?: boolean; confirm?: boolean },
  ) => Promise<MemoryEntry>;
  deleteMemory: (id: number) => Promise<{ deleted: number }>;
  clearMemories: (match?: string) => Promise<{ deleted: number }>;
  clearStaleMemories: () => Promise<{ deleted: number }>;
  answerMemoryNote: (id: number, messageId: number, deed: MemoryDeed) => Promise<MemoryAnswer>;
  // Spaces
  listSpaces: () => Promise<ChatSpace[]>;
  createSpace: (body: { name: string; description?: string; instructions?: string }) => Promise<ChatSpace>;
  updateSpace: (id: string, body: { name?: string; description?: string; instructions?: string }) => Promise<ChatSpace>;
  deleteSpace: (id: string) => Promise<{ deleted: boolean; id: string }>;
  listSpaceDocuments: (spaceId: string) => Promise<SpaceDocument[]>;
  uploadSpaceDocument: (spaceId: string, file: File) => Promise<SpaceDocument>;
  deleteSpaceDocument: (spaceId: string, docId: string) => Promise<{ deleted: boolean; id: string }>;
  // Git & Worktrees
  gitStatus: (workspaceRoot?: string) => Promise<GitStatusResponse>;
  gitDiff: (workspaceRoot?: string, path?: string, staged?: boolean) => Promise<{ diff: string }>;
  gitStage: (workspaceRoot: string, paths: string[]) => Promise<{ ok: boolean; message: string }>;
  gitUnstage: (workspaceRoot: string, paths: string[]) => Promise<{ ok: boolean; message: string }>;
  gitDiscard: (workspaceRoot: string, paths: string[]) => Promise<{ ok: boolean; message: string }>;
  gitCommit: (workspaceRoot: string, message: string) => Promise<{ ok: boolean; message: string }>;
  gitBranches: (workspaceRoot?: string) => Promise<GitBranchInfo[]>;
  gitCheckout: (workspaceRoot: string, branch: string, create?: boolean) => Promise<{ ok: boolean; message: string }>;
  gitLog: (workspaceRoot?: string, limit?: number) => Promise<GitLogEntry[]>;
  worktreeDiff: (sessionId: string) => Promise<{ diff: string }>;
  worktreeMerge: (sessionId: string) => Promise<{ merged: boolean; output: string }>;
  worktreeDiscard: (sessionId: string) => Promise<unknown>;
  // Dev servers & inspect
  listServers: (sessionId?: string) => Promise<DevServerInfo[]>;
  startServer: (sessionId: string, command: string, cwd?: string) => Promise<{ server: DevServerInfo; logs: string }>;
  serverLogs: (serverId: string, lines?: number) => Promise<{ server: DevServerInfo; logs: string }>;
  stopServer: (serverId: string) => Promise<DevServerInfo>;
  restartServer: (serverId: string) => Promise<{ server: DevServerInfo; logs: string }>;
  inspectLocalPage: (sessionId: string, url: string, screenshot?: boolean) => Promise<InspectResult>;
  /** The ports that the user allowed by hand for the project of this chat */
  allowedPorts: (sessionId: string) => Promise<{ ports: number[] }>;
  allowPort: (sessionId: string, port: number) => Promise<{ ports: number[] }>;
  takeBackPort: (sessionId: string, port: number) => Promise<{ ports: number[] }>;
  // Voice
  voice: (refresh?: boolean) => Promise<VoiceOverview>;
  changeVoiceEngine: (body: VoiceEngineChange) => Promise<VoiceOverview>;
  changeVoiceModel: (id: string, what: "get" | "pause" | "delete") => Promise<VoiceOverview>;
  tryVoice: (body: VoiceTry) => Promise<{ text: string }>;
  tellVoice: (line: string, commands: VoiceCommand[]) => Promise<{ taken: number }>;
}

export function buildV049Methods(
  req: <T>(path: string, init?: RequestInit) => Promise<T>,
  uploadRaw: <T>(path: string, file: File) => Promise<T>,
): V049Methods {
  const qWs = (ws?: string) => (ws ? `?workspace_root=${encodeURIComponent(ws)}` : "");
  return {
    listMemories: (q = "") => req(`/memories${q ? `?q=${encodeURIComponent(q)}` : ""}`),
    listStaleMemories: () => req("/memories?stale_only=true&limit=500"),
    createMemory: (body) => req("/memories", { method: "POST", body: JSON.stringify(body) }),
    updateMemory: (id, body) => req(`/memories/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
    deleteMemory: (id) => req(`/memories/${id}`, { method: "DELETE" }),
    clearMemories: (match = "") => req(`/memories${match ? `?match=${encodeURIComponent(match)}` : ""}`, { method: "DELETE" }),
    clearStaleMemories: () => req("/memories?stale_only=true", { method: "DELETE" }),
    answerMemoryNote: (id, messageId, deed) =>
      req(`/memories/${id}/answer`, { method: "POST", body: JSON.stringify({ message_id: messageId, do: deed }) }),

    listSpaces: () => req("/spaces"),
    createSpace: (body) => req("/spaces", { method: "POST", body: JSON.stringify(body) }),
    updateSpace: (id, body) => req(`/spaces/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body) }),
    deleteSpace: (id) => req(`/spaces/${encodeURIComponent(id)}`, { method: "DELETE" }),
    listSpaceDocuments: (spaceId) => req(`/spaces/${encodeURIComponent(spaceId)}/documents`),
    uploadSpaceDocument: (spaceId, file) =>
      uploadRaw(`/spaces/${encodeURIComponent(spaceId)}/documents?name=${encodeURIComponent(file.name)}`, file),
    deleteSpaceDocument: (spaceId, docId) =>
      req(`/spaces/${encodeURIComponent(spaceId)}/documents/${encodeURIComponent(docId)}`, { method: "DELETE" }),

    gitStatus: (ws) => req(`/workspaces/git/status${qWs(ws)}`),
    gitDiff: (ws, path = "", staged = false) => {
      const sp = new URLSearchParams();
      if (ws) sp.set("workspace_root", ws);
      if (path) sp.set("path", path);
      if (staged) sp.set("staged", "true");
      return req(`/workspaces/git/diff?${sp.toString()}`);
    },
    gitStage: (ws, paths) => req("/workspaces/git/stage", { method: "POST", body: JSON.stringify({ workspace_root: ws, paths }) }),
    gitUnstage: (ws, paths) => req("/workspaces/git/unstage", { method: "POST", body: JSON.stringify({ workspace_root: ws, paths }) }),
    gitDiscard: (ws, paths) => req("/workspaces/git/discard", { method: "POST", body: JSON.stringify({ workspace_root: ws, paths }) }),
    gitCommit: (ws, message) => req("/workspaces/git/commit", { method: "POST", body: JSON.stringify({ workspace_root: ws, message }) }),
    gitBranches: (ws) => req(`/workspaces/git/branches${qWs(ws)}`),
    gitCheckout: (ws, branch, create = false) =>
      req("/workspaces/git/checkout", { method: "POST", body: JSON.stringify({ workspace_root: ws, branch, create }) }),
    gitLog: (ws, limit = 20) => {
      const sp = new URLSearchParams({ limit: String(limit) });
      if (ws) sp.set("workspace_root", ws);
      return req(`/workspaces/git/log?${sp.toString()}`);
    },
    worktreeDiff: (sid) => req(`/sessions/${encodeURIComponent(sid)}/worktree/diff`),
    worktreeMerge: (sid) => req(`/sessions/${encodeURIComponent(sid)}/worktree/merge`, { method: "POST" }),
    worktreeDiscard: (sid) => req(`/sessions/${encodeURIComponent(sid)}/worktree/discard`, { method: "POST" }),

    listServers: (sid) => req(`/servers${sid ? `?session_id=${encodeURIComponent(sid)}` : ""}`),
    startServer: (sid, command, cwd) =>
      req(`/sessions/${encodeURIComponent(sid)}/servers`, { method: "POST", body: JSON.stringify({ command, cwd }) }),
    serverLogs: (id, lines = 120) => req(`/servers/${encodeURIComponent(id)}/logs?lines=${lines}`),
    stopServer: (id) => req(`/servers/${encodeURIComponent(id)}/stop`, { method: "POST" }),
    restartServer: (id) => req(`/servers/${encodeURIComponent(id)}/restart`, { method: "POST" }),
    inspectLocalPage: (sid, url, screenshot = false) =>
      req(`/sessions/${encodeURIComponent(sid)}/servers/inspect`, { method: "POST", body: JSON.stringify({ url, screenshot }) }),
    allowedPorts: (sid) => req(`/sessions/${encodeURIComponent(sid)}/servers/allowed`),
    allowPort: (sid, port) =>
      req(`/sessions/${encodeURIComponent(sid)}/servers/allowed`, { method: "POST", body: JSON.stringify({ port }) }),
    takeBackPort: (sid, port) => req(`/sessions/${encodeURIComponent(sid)}/servers/allowed/${port}`, { method: "DELETE" }),

    voice: (refresh = false) => req(`/voice${refresh ? "?refresh=true" : ""}`),
    changeVoiceEngine: (body) => req("/voice/engine", { method: "POST", body: JSON.stringify(body) }),
    changeVoiceModel: (id, what) => req("/voice/model", { method: "POST", body: JSON.stringify({ id, do: what }) }),
    tryVoice: (body) => req("/voice/try", { method: "POST", body: JSON.stringify(body) }),
    tellVoice: (line, commands) => req(`/voice/line/${line}`, { method: "POST", body: JSON.stringify(commands) }),
  };
}
