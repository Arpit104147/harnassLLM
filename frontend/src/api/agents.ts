/** Multi-Agent Mode (0.9.4 phase 11): its settings and the runs of a chat. Only for models at a cloud service. */

export type AgentMode = "sequential" | "parallel";
export type AgentRole = "architect" | "developer" | "reviewer" | "tester" | "debugger" | "researcher";
/** In the order they work: the researcher first, because it finds the facts that the others need */
export const AGENT_ROLES: AgentRole[] = ["researcher", "architect", "developer", "reviewer", "tester", "debugger"];

export interface MultiAgentSettings {
  multi_agent_enabled: boolean;
  multi_agent_confirmed: string;
  multi_agent_mode: AgentMode;
  multi_agent_max_agents: number;
  multi_agent_max_parallel: number;
  multi_agent_max_tokens: number;
  multi_agent_max_cost: number;
  multi_agent_max_minutes: number;
  warning_title: string;
  warning_text: string;
  spend_note: string;
  /** What the user should know, such as that the mode is off again after the app was closed */
  note?: string;
}

export type MultiAgentLimits = Pick<
  MultiAgentSettings,
  | "multi_agent_mode"
  | "multi_agent_max_agents"
  | "multi_agent_max_parallel"
  | "multi_agent_max_tokens"
  | "multi_agent_max_cost"
  | "multi_agent_max_minutes"
>;

export interface ChangeMultiAgent extends Partial<MultiAgentLimits> {
  enabled?: boolean;
  /** The warning, word for word: needed to turn the mode on */
  confirmation?: string;
}

export type AgentStatus =
  | "waiting" | "running" | "done" | "failed" | "cancelled" | "blocked" | "stopped" | "conflict" | "merged";

export interface AgentProgress {
  id: string;
  number: number;
  role: AgentRole;
  title: string;
  status: AgentStatus;
  note: string;
  files: string[];
  changed: string[];
  tokens: number;
  cost: number;
  requests: number;
  in_flight: number;
  /** Actions that the permission mode of the chat did not allow without a question */
  refused?: number;
}

/** Work of an agent that was not merged. It is on a branch of the project. */
export interface AgentWork {
  session_id: string;
  chat_id: string;
  title: string;
  role: string;
  branch: string;
  project: string;
  folder: string;
}

export interface AgentRun {
  id: string;
  model_id: string;
  mode: AgentMode;
  status: "running" | "done" | "failed" | "stopped" | "cancelled" | "conflict";
  note: string;
  limits: { max_agents: number; max_parallel: number; max_tokens: number; max_cost: number; max_minutes: number };
  used_tokens: number;
  used_cost: number;
  in_flight: number;
  seconds: number;
  spend_note: string;
  /** Said when the service does not tell its prices, so that the spending limit cannot count */
  price_note?: string;
  agents: AgentProgress[];
}

export interface AgentsStatus {
  allowed: boolean;
  reason: string;
  running: boolean;
  run: AgentRun | null;
  price_note?: string;
  kept?: AgentWork[];
  /** The tasks of the chat's long job that agents can take now */
  job_tasks?: JobTaskForAgents[];
}

/** A task of the long job, as the server hands it to an agent */
export interface JobTaskForAgents extends AgentTaskRequest {
  id: string;
}

export interface AgentTaskRequest {
  /** Its name in `depends_on`, and in the long job when it comes from there */
  id?: string;
  title: string;
  details?: string;
  role?: AgentRole;
  files?: string[];
  depends_on?: string[];
}

export interface StartAgents {
  goal: string;
  mode?: AgentMode;
  roles?: AgentRole[];
  tasks?: AgentTaskRequest[];
  /** The tasks are those of the long job, which are ticked there when they are done */
  from_job?: boolean;
}

export interface AgentsMethods {
  /** Ask for the key that shows later that a wish comes from this window. Only when the window opens, before a chat works */
  openWindow(): Promise<void>;
  getMultiAgent(): Promise<MultiAgentSettings>;
  changeMultiAgent(change: ChangeMultiAgent): Promise<MultiAgentSettings>;
  agentsStatus(sessionId: string): Promise<AgentsStatus>;
  startAgents(sessionId: string, body: StartAgents): Promise<AgentsStatus>;
  cancelAgents(sessionId: string, agentId?: string): Promise<AgentsStatus>;
  /** What agents of all chats left on their branches */
  keptAgentWork(): Promise<AgentWork[]>;
  decideAgentWork(agentSessionId: string, keep: boolean): Promise<AgentWork[]>;
}

/** Sent to the window when the settings of the mode were changed in it */
export const AGENTS_CHANGED = "harnass-agents-changed";
/** Sent to the window when agents have begun to work in the open chat */
export const AGENTS_STARTED = "harnass-agents-started";

export function buildAgentsMethods(req: <T>(path: string, init?: RequestInit) => Promise<T>): AgentsMethods {
  const agents = (id: string) => `/sessions/${encodeURIComponent(id)}/agents`;
  // Only here, in the memory of the window: other programs can read what a browser stores
  let windowKey: Promise<string> = Promise.resolve("");
  const signed = async (body: object) => JSON.stringify({ ...body, window_key: await windowKey });
  return {
    openWindow: async () => {
      windowKey = req<{ key: string }>("/settings/multi-agent/window", { method: "POST" }).then(
        (answer) => answer.key,
        () => "",
      );
      await windowKey;
    },
    getMultiAgent: () => req("/settings/multi-agent"),
    changeMultiAgent: async (change) => req("/settings/multi-agent", { method: "PUT", body: await signed(change) }),
    agentsStatus: (id) => req(agents(id)),
    startAgents: async (id, body) => req(agents(id), { method: "POST", body: await signed(body) }),
    cancelAgents: (id, agentId) =>
      req(`${agents(id)}${agentId ? `/${encodeURIComponent(agentId)}` : ""}/cancel`, { method: "POST" }),
    keptAgentWork: () => req("/agents/kept"),
    decideAgentWork: (id, keep) =>
      req(`/agents/kept/${encodeURIComponent(id)}`, { method: "POST", body: JSON.stringify({ keep }) }),
  };
}
