import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AGENTS_CHANGED, AGENTS_STARTED, type AgentRun, type AgentsStatus, type AgentWork, type MultiAgentSettings } from "../api/agents";
import { HarnassClient } from "../api/client";
import { AgentsPanel } from "../features/job/AgentsPanel";
import { draftsOfJob, draftsOfText, readTasks, requestOf, waitsFor } from "../features/job/agentTasks";
import { AgentsNotice } from "../features/settings/AgentsNotice";
import { AgentsPage } from "../features/settings/AgentsPage";
import { useAgentsRun } from "../state/useAgentsRun";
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

  it("keeps the role and the order of a task while its line is changed, moved or another one is added", () => {
    const first = draftsOfText("Page: ui\nServer", []);
    const [page, server] = first;
    const set = [page, { ...server, role: "tester" as const, waits: [page.id] }];
    const same = { id: server.id, role: "tester", waits: [page.id] };
    expect(draftsOfText("Page: ui\nServer and API", set)[1]).toMatchObject({ ...same, title: "Server and API" });
    expect(draftsOfText("Server\nPage: ui, css", set)).toMatchObject([same, { id: page.id, files: "ui, css" }]);
    expect(draftsOfText("Docs\nPage\nServer", set).map((t) => t.role)).toEqual(["developer", "developer", "tester"]);
    // Nobody waits for a task that is gone
    expect(draftsOfText("Server", set)).toMatchObject([{ id: server.id, role: "tester", waits: [] }]);
  });

  it("sends only what agents get, and finds who waits for whom through others", () => {
    const [a, b, c] = draftsOfJob([{ id: "a", title: "A" }, { id: "b", title: "B" }, { id: "c", title: "C", depends_on: ["b"] }], 2);
    expect([a, b, c].map((t) => t.taken)).toEqual([true, true, false]);
    const list = [a, { ...b, waits: ["a"], files: "src , , docs/" }, { ...c, taken: true }];
    expect(waitsFor(list, "c", "a")).toBe(true);
    expect(waitsFor(list, "a", "c")).toBe(false);
    expect(requestOf([{ ...a, taken: false }, ...list.slice(1)])).toEqual([
      { id: "b", title: "B", role: "developer", files: ["src", "docs/"], depends_on: [] },
      { id: "c", title: "C", role: "developer", files: [], depends_on: ["b"] },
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

function panel(first: AgentsStatus, more: object = {}, state: object = {}) {
  const client = {
    agentsStatus: vi.fn(async () => first),
    getMultiAgent: vi.fn(async () => settings({ multi_agent_enabled: true })),
    startAgents: vi.fn(async () => first),
    decideAgentWork: vi.fn(async () => []),
    ...more,
  };
  render(<AgentsPanel h={{ client, activeSession: { id: "s1" }, ...state } as unknown as Harness} />);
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

  const ofJob = ["Routes", "Docs", "Tests"].map((title) => ({ id: `id_${title}`, title, details: `About ${title}` }));
  const parallelMode = (most = 4) => ({
    getMultiAgent: vi.fn(async () => settings({ multi_agent_enabled: true, multi_agent_mode: "parallel", multi_agent_max_agents: most })),
  });

  it("fills in the ready tasks of the long job, and starts only what the user left in", async () => {
    const begun = vi.fn();
    window.addEventListener(AGENTS_STARTED, begun);
    const save = vi.fn(async () => true);
    const client = panel(status({ job_tasks: ofJob }), parallelMode(), { job: { current: { goal: "Build the shop", updated_at: "1" }, save } });
    fireEvent.click(await screen.findByRole("button", { name: "Use the 3 ready tasks of the long job" }));
    const list = await screen.findByRole("list", { name: "Tasks for the agents" });
    expect(save).toHaveBeenCalledWith("s1"); // what was just typed into the job's list counts
    expect(client.startAgents).not.toHaveBeenCalled(); // the user sees them first
    expect(screen.getByLabelText("Goal for the agents")).toHaveValue("Build the shop");
    const rows = within(list).getAllByRole("listitem");
    ["Routes", "Docs", "Tests"].forEach((title, i) => expect(within(rows[i]).getByRole("checkbox", { name: title })).toBeChecked());

    fireEvent.click(within(rows[1]).getByRole("checkbox", { name: "Docs" }));
    fireEvent.change(screen.getByLabelText("Files that Routes may change"), { target: { value: "src/routes, src/app.py" } });
    fireEvent.click(screen.getByRole("combobox", { name: "Role for Tests" }));
    fireEvent.click(screen.getByRole("option", { name: "tester" }));
    const waits = within(rows[2]).getByRole("group", { name: "What Tests waits for" });
    expect(within(waits).queryByRole("checkbox", { name: "Docs" })).toBeNull(); // nobody waits for what was left out
    fireEvent.click(within(waits).getByRole("checkbox", { name: "Routes" }));
    expect(within(rows[2]).getByText("Waits for: Routes")).toBeInTheDocument();
    // The other way round would be a circle
    expect(within(rows[0]).getByRole("checkbox", { name: "Tests" })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: "Start agents" }));
    await waitFor(() =>
      expect(client.startAgents).toHaveBeenCalledWith("s1", {
        goal: "Build the shop",
        mode: "parallel",
        from_job: true,
        tasks: [
          { id: "id_Routes", title: "Routes", role: "developer", files: ["src/routes", "src/app.py"], depends_on: [] },
          { id: "id_Tests", title: "Tests", role: "tester", files: [], depends_on: ["id_Routes"] },
        ],
      }),
    );
    await waitFor(() => expect(begun).toHaveBeenCalledTimes(1));
    window.removeEventListener(AGENTS_STARTED, begun);
  });

  it("shows the tasks of the job anew when it has changed meanwhile, and keeps what was chosen", async () => {
    let tasksNow = ofJob;
    const why = "The long job has changed meanwhile. Look at its tasks again.";
    panel(status(), {
      ...parallelMode(),
      agentsStatus: vi.fn(async () => status({ job_tasks: tasksNow })),
      startAgents: vi.fn(async () => {
        tasksNow = ofJob.slice(0, 2);
        throw new Error(why);
      }),
    }, { job: { current: { goal: "g", updated_at: "1" }, save: async () => true } });
    fireEvent.click(await screen.findByRole("button", { name: /ready tasks of the long job/ }));
    fireEvent.change(await screen.findByLabelText("Files that Routes may change"), { target: { value: "src" } });
    fireEvent.click(screen.getByRole("button", { name: "Start agents" }));
    expect(await screen.findByText(why)).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByLabelText("Files that Tests may change")).toBeNull());
    expect(screen.getByLabelText("Files that Routes may change")).toHaveValue("src");
  });

  it("takes as many tasks of the job as a run may have, and says when there are too many", async () => {
    panel(status({ job_tasks: ofJob }), { ...parallelMode(2) }, { job: { current: { goal: "g", updated_at: "1" }, save: async () => true } });
    fireEvent.click(await screen.findByRole("button", { name: /ready tasks of the long job/ }));
    const list = await screen.findByRole("list", { name: "Tasks for the agents" });
    const rows = within(list).getAllByRole("listitem");
    const last = within(rows[2]).getByRole("checkbox", { name: "Tests" });
    expect(last).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Start agents" })).toBeEnabled();
    fireEvent.click(last);
    expect(screen.getByRole("status")).toHaveTextContent("A run has at most 2 agents, as set in Settings. Leave out 1.");
    expect(screen.getByRole("button", { name: "Start agents" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Do not use the job's tasks" }));
    expect(screen.getByLabelText("Tasks, one per line")).toBeInTheDocument();
  });

  it("lets typed tasks have a role and an order too, also without a job", async () => {
    const client = panel(status(), parallelMode());
    const box = await screen.findByLabelText("Tasks, one per line");
    expect(screen.queryByRole("button", { name: /of the long job/ })).toBeNull();
    fireEvent.change(box, { target: { value: "Page: ui/page.tsx\nServer" } });
    fireEvent.click(screen.getByRole("combobox", { name: "Role for Page" }));
    fireEvent.click(screen.getByRole("option", { name: "reviewer" }));
    fireEvent.click(within(screen.getByRole("group", { name: "What Page waits for" })).getByRole("checkbox", { name: "Server" }));
    fireEvent.change(screen.getByLabelText("Goal for the agents"), { target: { value: "Build it" } });
    fireEvent.click(screen.getByRole("button", { name: "Start agents" }));
    await waitFor(() => expect(client.startAgents).toHaveBeenCalled());
    const [, body] = client.startAgents.mock.calls[0] as unknown as [string, { tasks: { id: string }[] }];
    expect(body).toEqual({
      goal: "Build it",
      mode: "parallel",
      tasks: [
        { id: expect.any(String), title: "Page", role: "reviewer", files: ["ui/page.tsx"], depends_on: [body.tasks[1].id] },
        { id: expect.any(String), title: "Server", role: "developer", files: [], depends_on: [] },
      ],
    });
  });
});

describe("the end of a run", () => {
  it("is noticed while the Tasks tab is closed, and only for a run that was at work", async () => {
    vi.useFakeTimers();
    try {
      let running = false;
      const client = { agentsStatus: vi.fn(async () => status({ running })) } as unknown as HarnassClient;
      const ended = vi.fn();
      const { rerender, unmount } = renderHook(({ id }) => useAgentsRun(client, id, ended), { initialProps: { id: "s1" as string | null } });
      const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
      await pass(10_000);
      expect(client.agentsStatus).toHaveBeenCalledTimes(1); // nothing is at work, so it does not ask again
      running = true;
      fireEvent(window, new Event(AGENTS_STARTED));
      await pass(5_000);
      expect(client.agentsStatus).toHaveBeenCalledTimes(4);
      expect(ended).not.toHaveBeenCalled();
      running = false;
      await pass(2_000);
      expect(ended).toHaveBeenCalledExactlyOnceWith("s1");
      // One that was over before the first look counts too
      fireEvent(window, new Event(AGENTS_STARTED));
      await pass(0);
      expect(ended).toHaveBeenCalledTimes(2);
      // Another chat, and none
      running = true;
      rerender({ id: "s2" });
      await pass(0);
      expect(client.agentsStatus).toHaveBeenLastCalledWith("s2");
      const asked = vi.mocked(client.agentsStatus).mock.calls.length;
      rerender({ id: null });
      await pass(10_000);
      expect(client.agentsStatus).toHaveBeenCalledTimes(asked);
      unmount();
    } finally {
      vi.useRealTimers();
    }
  });
});
