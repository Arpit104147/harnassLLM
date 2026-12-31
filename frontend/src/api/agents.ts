/** Multi-Agent Mode (0.9.4 phase 11): its settings and the runs of a chat. Only for models at a cloud service. */

export type AgentMode = "sequential" | "parallel";
export type AgentRole = "architect" | "developer" | "reviewer" | "tester" | "debugger" | "researcher";
export const AGENT_ROLES: AgentRole[] = ["architect", "developer", "reviewer", "tester", "debugger", "researcher"];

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
  agents: AgentProgress[];
}

export interface AgentsStatus {
  allowed: boolean;
  reason: string;
  running: boolean;
  run: AgentRun | null;
}

export interface AgentTaskRequest {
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
}

export interface AgentsMethods {
  getMultiAgent(): Promise<MultiAgentSettings>;
  changeMultiAgent(change: ChangeMultiAgent): Promise<MultiAgentSettings>;
  agentsStatus(sessionId: string): Promise<AgentsStatus>;
  startAgents(sessionId: string, body: StartAgents): Promise<AgentsStatus>;
  cancelAgents(sessionId: string, agentId?: string): Promise<AgentsStatus>;
}

export function buildAgentsMethods(req: <T>(path: string, init?: RequestInit) => Promise<T>): AgentsMethods {
  const agents = (id: string) => `/sessions/${encodeURIComponent(id)}/agents`;
  return {
    getMultiAgent: () => req("/settings/multi-agent"),
    changeMultiAgent: (change) => req("/settings/multi-agent", { method: "PUT", body: JSON.stringify(change) }),
    agentsStatus: (id) => req(agents(id)),
    startAgents: (id, body) => req(agents(id), { method: "POST", body: JSON.stringify(body) }),
    cancelAgents: (id, agentId) =>
      req(`${agents(id)}${agentId ? `/${encodeURIComponent(agentId)}` : ""}/cancel`, { method: "POST" }),
  };
}
