import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AGENTS_CHANGED, type AgentRun, type AgentsStatus, type AgentWork, type MultiAgentSettings } from "../api/agents";
import { HarnassClient } from "../api/client";
import { AgentsPanel, readTasks } from "../features/job/AgentsPanel";
import { AgentsNotice } from "../features/settings/AgentsNotice";
import { AgentsPage } from "../features/settings/AgentsPage";
import type { Harness } from "../state/useHarness";

const TITLE = "WARNING — HIGH API CREDIT CONSUMPTION";
const TEXT =
  "Multi-Agent Mode may significantly increase API credit usage, token consumption and execution costs by running multiple independent AI agents. Enable this feature only if you understand and accept the additional costs.";

function settings(extra: Partial<MultiAgentSettings> = {}): MultiAgentSettings {
  return {
    multi_agent_enabled: false,
    multi_agent_confirmed: "",
    multi_agent_mode: "sequential",
    multi_agent_max_agents: 4,
    multi_agent_max_parallel: 2,
    multi_agent_max_tokens: 200000,
    multi_agent_max_cost: 1,
    multi_agent_max_minutes: 30,
    warning_title: TITLE,
    warning_text: TEXT,
    spend_note: "estimated; the provider may bill slightly more",
    ...extra,
  };
}

describe("Multi-Agent Mode in Settings", () => {
  it("is off, and turns on only after the warning is accepted", async () => {
    const client = {
      getMultiAgent: vi.fn(async () => settings()),
      changeMultiAgent: vi.fn(async () => settings({ multi_agent_enabled: true, multi_agent_confirmed: "2026-12-31T10:00:00+00:00" })),
    };
    render(<AgentsPage client={client as unknown as HarnassClient} />);
    const toggle = await screen.findByRole("switch", { name: "Multi-Agent Mode" });
    expect(toggle).toHaveAttribute("aria-checked", "false");
    fireEvent.click(toggle);
    expect(screen.getByText(TEXT)).toBeInTheDocument();
    const turnOn = screen.getByRole("button", { name: "Turn on Multi-Agent Mode" });
    expect(turnOn).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(client.changeMultiAgent).not.toHaveBeenCalled();

    fireEvent.click(toggle);
    fireEvent.click(screen.getByRole("checkbox", { name: "I understand and accept the additional costs" }));
    fireEvent.click(screen.getByRole("button", { name: "Turn on Multi-Agent Mode" }));
    await waitFor(() => expect(client.changeMultiAgent).toHaveBeenCalledWith({ enabled: true, confirmation: `${TITLE} ${TEXT}` }));
    expect(await screen.findByRole("switch", { name: "Multi-Agent Mode" })).toHaveAttribute("aria-checked", "true");
  });
});

describe("parallel tasks", () => {
  it("reads one task per line, with the files it owns after a colon", () => {
    expect(readTasks("Page: ui/page.tsx, ui/style.css\n\nServer\n")).toEqual([
      { title: "Page", files: ["ui/page.tsx", "ui/style.css"] },
      { title: "Server", files: [] },
    ]);
  });
});

describe("the window's key", () => {
  it("is asked for once, kept only in memory, and sent with what only the user may do", async () => {
    const sent: { path: string; body: unknown }[] = [];
    const answers: Record<string, unknown> = { "/settings/multi-agent/window": { key: "of-this-window" } };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const path = new URL(url).pathname;
        sent.push({ path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
        return new Response(JSON.stringify(answers[path] ?? {}), { status: 200, headers: { "Content-Type": "application/json" } });
      }),
    );
    try {
      const client = new HarnassClient({ url: "http://127.0.0.1:1", token: "t" });
      await client.openWindow();
      await client.changeMultiAgent({ enabled: true });
      await client.startAgents("s1", { goal: "g" });
      expect(sent.map((s) => s.body)).toEqual([
        undefined,
        { enabled: true, window_key: "of-this-window" },
        { goal: "g", window_key: "of-this-window" },
      ]);
      expect(JSON.stringify({ ...window.localStorage, ...window.sessionStorage })).not.toContain("of-this-window");
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("the line in the window", () => {
  it("shows whenever the mode was turned on, also by somebody else, until it is dismissed", async () => {
    window.localStorage.clear();
    let on = settings();
    const client = {
      getMultiAgent: vi.fn(async () => on),
      keptAgentWork: vi.fn(async () => []),
    } as unknown as HarnassClient;
    const open = vi.fn();
    const { unmount } = render(<AgentsNotice client={client} onOpen={open} />);
    await waitFor(() => expect(client.getMultiAgent).toHaveBeenCalled());
    expect(screen.queryByRole("status")).toBeNull();
    on = settings({ multi_agent_enabled: true, multi_agent_confirmed: "2026-12-31T10:00:00+00:00" });
    fireEvent(window, new Event(AGENTS_CHANGED));
    expect(await screen.findByText(/Multi-Agent Mode was turned on/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show" }));
    expect(open).toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText(/was turned on/)).toBeNull();
    unmount();
    // Turned on another time: it shows again, also after a restart
    on = settings({ multi_agent_enabled: true, multi_agent_confirmed: "2026-12-31T11:00:00+00:00" });
    render(<AgentsNotice client={client} onOpen={open} />);
    expect(await screen.findByText(/Multi-Agent Mode was turned on/)).toBeInTheDocument();
  });

  it("says at the start that agents left work", async () => {
    window.localStorage.clear();
    const client = {
      getMultiAgent: async () => settings(),
      keptAgentWork: async () => [work("a"), work("b")],
    } as unknown as HarnassClient;
    render(<AgentsNotice client={client} onOpen={() => undefined} />);
    expect(await screen.findByText(/2 agents left work that was not merged/)).toBeInTheDocument();
  });
});

const work = (id: string): AgentWork => ({
  session_id: id,
  chat_id: "s1",
  title: `Agent ${id}`,
  role: "developer",
  branch: `harnass/agent-developer-${id}`,
  project: "/home/me/shop",
  folder: "",
});

function status(extra: Partial<AgentsStatus> = {}): AgentsStatus {
  return { allowed: true, reason: "", running: false, run: null, ...extra };
}

const run = (extra: Partial<AgentRun> = {}): AgentRun => ({
  id: "r1",
  model_id: "cloud/openai/gpt-5",
  mode: "parallel",
  status: "stopped",
  note: "",
  limits: { max_agents: 4, max_parallel: 2, max_tokens: 200000, max_cost: 1, max_minutes: 30 },
  used_tokens: 1200,
  used_cost: 0,
  in_flight: 0,
  seconds: 3,
  spend_note: "estimated; the provider may bill slightly more",
  agents: [
    { id: "a1", number: 1, role: "developer", title: "one", status: "stopped", note: "", files: [], changed: [], tokens: 1200, cost: 0, requests: 2, in_flight: 0, refused: 2 },
  ],
  ...extra,
});

function panel(first: AgentsStatus, more: object = {}) {
  const client = {
    agentsStatus: vi.fn(async () => first),
    getMultiAgent: vi.fn(async () => settings({ multi_agent_enabled: true })),
    startAgents: vi.fn(async () => first),
    decideAgentWork: vi.fn(async () => []),
    ...more,
  };
  render(<AgentsPanel h={{ client, activeSession: { id: "s1" } } as unknown as Harness} />);
  return client;
}

describe("the agents of a chat", () => {
  it("says that prices are unknown before the start and during a run, and what was refused", async () => {
    const said = "The service does not tell its prices, so the spending limit cannot count.";
    panel(status({ price_note: said, run: run({ price_note: said }) }));
    expect(await screen.findAllByText(said)).toHaveLength(2);
    expect(screen.getByRole("status")).toHaveTextContent("price unknown");
    expect(screen.queryByText(/0\.0000/)).toBeNull();
    expect(screen.getByText(/2 actions were refused/)).toBeInTheDocument();
  });

  it("shows where work is that was not merged, and deletes it only after a second press", async () => {
    const client = panel(status({ kept: [work("a")] }));
    expect(await screen.findByText("harnass/agent-developer-a")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(client.decideAgentWork).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Delete this work" }));
    await waitFor(() => expect(client.decideAgentWork).toHaveBeenCalledWith("a", false));
    fireEvent.click(screen.getByRole("button", { name: "Keep" }));
    await waitFor(() => expect(client.decideAgentWork).toHaveBeenCalledWith("a", true));
  });

  it("follows a change of the settings, and lets the researcher begin", async () => {
    let mode: "sequential" | "parallel" = "parallel";
    const client = panel(status(), { getMultiAgent: vi.fn(async () => settings({ multi_agent_enabled: true, multi_agent_mode: mode })) });
    expect(await screen.findByLabelText("Tasks, one per line")).toBeInTheDocument();
    mode = "sequential";
    fireEvent(window, new Event(AGENTS_CHANGED));
    fireEvent.click(await screen.findByRole("checkbox", { name: "researcher" }));
    fireEvent.change(screen.getByLabelText("Goal for the agents"), { target: { value: "Build it" } });
    fireEvent.click(screen.getByRole("button", { name: "Start agents" }));
    await waitFor(() =>
      expect(client.startAgents).toHaveBeenCalledWith("s1", {
        goal: "Build it",
        mode: "sequential",
        roles: ["researcher", "architect", "developer", "reviewer", "tester"],
      }),
    );
  });
});
