import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { HarnassClient, McpServer } from "../api/client";
import { McpPage } from "../features/mcp/McpPage";

const tool = (name: string, extra: Partial<McpServer["tools"][number]> = {}) => ({
  name,
  description: `About ${name}`,
  tokens: 50,
  ticked: false,
  ...extra,
});

function aServer(name: string, extra: Partial<McpServer> = {}): McpServer {
  return { name, command: `npx ${name}`, url: "", keys: [], enabled: true, state: "ready", problem: "", notes: [], tools: [], ...extra };
}

function setup(servers: McpServer[]) {
  let now = servers;
  const patch = (name: string, change: Partial<McpServer>) =>
    (now = now.map((s) => (s.name === name ? { ...s, ...change } : s)));
  const client = {
    listMcpServers: vi.fn(async () => now),
    addMcpServers: vi.fn(async () => (now = [...now, aServer("new", { enabled: false, state: "off" })])),
    changeMcpServer: vi.fn(async () => now),
    removeMcpServer: vi.fn(async (name: string) => (now = now.filter((s) => s.name !== name))),
    switchMcpServer: vi.fn(async (name: string, enabled: boolean) =>
      patch(name, { enabled, state: enabled ? "starting" : "off" }),
    ),
    restartMcpServer: vi.fn(async (name: string) => patch(name, { state: "starting" })),
    tickMcpTools: vi.fn(async (name: string, names: string[]) =>
      patch(name, { tools: now.find((s) => s.name === name)!.tools.map((t) => ({ ...t, ticked: names.includes(t.name) })) }),
    ),
  };
  const onRulesChanged = vi.fn();
  render(<McpPage client={client as unknown as HarnassClient} onRulesChanged={onRulesChanged} />);
  return { client, onRulesChanged, set: (next: McpServer[]) => (now = next) };
}

const open = async (name: string) => fireEvent.click(await screen.findByRole("button", { name }));
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe("extra tools", () => {
  it("shows what each tool costs, and ticks single ones at once", async () => {
    const { client } = setup([
      aServer("files", { tools: [tool("read", { ticked: true }), tool("write", { tokens: 70 })] }),
      aServer("off", { enabled: false, state: "off", tools: [tool("x", { ticked: true, tokens: 900 })] }),
    ]);
    await open("files");
    expect(screen.getByText("50 tokens", { selector: "strong" })).toBeInTheDocument();
    expect(screen.getByText("1 of 2 tools")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("checkbox", { name: "write" }));
    expect(screen.getByRole("checkbox", { name: "write" })).toBeChecked();
    expect(client.tickMcpTools).toHaveBeenLastCalledWith("files", ["read", "write"]);
    expect(screen.getByText("120 tokens", { selector: "strong" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Tick none" }));
    expect(client.tickMcpTools).toHaveBeenLastCalledWith("files", []);
    expect(await screen.findByText(/No tool is ticked yet.*counts from the next new chat or session/)).toBeInTheDocument();
  });

  it("finds a tool in a long list, and changes only what is shown", async () => {
    const { client } = setup([
      aServer("big", { tools: Array.from({ length: 100 }, (_, n) => tool(`tool_${n}`, { ticked: n === 3 })) }),
    ]);
    await open("big");
    expect(screen.getAllByRole("checkbox")).toHaveLength(100);
    type("Find a tool of big", "tool_7 about");
    expect(screen.getAllByRole("checkbox")).toHaveLength(11);
    fireEvent.click(screen.getByRole("button", { name: "Tick all" }));
    expect(client.tickMcpTools.mock.lastCall?.[1]).toHaveLength(12);
    type("Find a tool of big", "nothing like it");
    expect(screen.getByText("No tool matches.")).toBeInTheDocument();
  });

  it("switches a server on, and explains one that does not start", async () => {
    const { client, set } = setup([aServer("files", { enabled: false, state: "off" })]);
    fireEvent.click(await screen.findByRole("switch", { name: "Use files" }));
    expect(client.switchMcpServer).toHaveBeenCalledWith("files", true);
    expect(screen.getByText(/The first time can take a minute/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Start again" })).toBeDisabled();
    set([aServer("files", { state: "failed", problem: "The program was not found.", notes: ["line 1", "line 2"] })]);
    expect(await screen.findByText("The program was not found.", undefined, { timeout: 3000 })).toBeInTheDocument();
    expect(screen.getByText(/line 1\s+line 2/)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Start again" }));
    expect(client.restartMcpServer).toHaveBeenCalledWith("files");
  });

  it("does not let an older answer undo a click", async () => {
    vi.useFakeTimers();
    try {
      const { client } = setup([aServer("files", { tools: [tool("read")] })]);
      await act(async () => vi.advanceTimersByTimeAsync(10));
      fireEvent.click(screen.getByRole("button", { name: "files" }));
      const old = [aServer("files", { tools: [tool("read")] })];
      let answer = (_: McpServer[]) => {};
      client.listMcpServers.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)));
      await act(async () => vi.advanceTimersByTimeAsync(1500));
      fireEvent.click(screen.getByRole("checkbox", { name: "read" }));
      await act(async () => answer(old));
      expect(screen.getByRole("checkbox", { name: "read" })).toBeChecked();

      // Two quick clicks: the first answer comes last
      const [first, second] = [0, 1].map(() => {
        let give = (_: McpServer[]) => {};
        client.tickMcpTools.mockImplementationOnce(() => new Promise((resolve) => (give = resolve)));
        fireEvent.click(screen.getByRole("checkbox", { name: "read" }));
        return (ticked: boolean) => give([aServer("files", { tools: [tool("read", { ticked, tokens: 77 })] })]);
      });
      await act(async () => second(true));
      expect(screen.getByRole("checkbox", { name: "read" })).toBeChecked();
      expect(screen.getByText("77 tokens", { selector: "strong" })).toBeInTheDocument();
      await act(async () => first(false));
      expect(screen.getByRole("checkbox", { name: "read" })).toBeChecked();
    } finally {
      vi.useRealTimers();
    }
  });

  it("adds a server from pasted text and says why text cannot be used", async () => {
    const { client } = setup([]);
    fireEvent.click(await screen.findByRole("button", { name: "Add a server" }));
    expect(screen.getByRole("button", { name: "Add" })).toBeDisabled();
    type("Text from the guide of the server", "nonsense");
    client.addMcpServers.mockRejectedValueOnce(new Error("This text cannot be read."));
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This text cannot be read.");
    expect(screen.getByLabelText("Text from the guide of the server")).toHaveValue("nonsense");
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByRole("button", { name: "new", expanded: true })).toBeInTheDocument();
  });

  it("adds a server from the form", async () => {
    const { client } = setup([]);
    fireEvent.click(await screen.findByRole("button", { name: "Add a server" }));
    fireEvent.click(screen.getByRole("radio", { name: "Fill in a form" }));
    type("Name", "web");
    type("Command", "will not be used");
    fireEvent.click(screen.getByRole("radio", { name: "An address" }));
    type("Address", " https://example.com/mcp ");
    type("Name 1", "Authorization");
    type("Value 1", "Bearer abc");
    expect(screen.getByLabelText("Value 1")).toHaveAttribute("type", "password");
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    await waitFor(() => expect(client.addMcpServers).toHaveBeenCalled());
    expect(JSON.parse((client.addMcpServers.mock.lastCall as unknown as [string])[0])).toEqual({
      mcpServers: {
        web: { command: "", url: "https://example.com/mcp", env: {}, headers: { Authorization: "Bearer abc" } },
      },
    });
  });

  it("asks for a missing key, keeps the saved ones, and removes a server after a question", async () => {
    const { client, onRulesChanged } = setup([
      aServer("mail", {
        keys: [
          { name: "USER", missing: false },
          { name: "KEY", missing: true },
        ],
      }),
    ]);
    await open("mail");
    expect(screen.getByText("It still needs KEY.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Fill in" }));
    expect(screen.getByLabelText("Value 1")).toHaveAttribute("placeholder", "Saved. Type to replace it");
    type("Value 2", "k-1");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(client.changeMcpServer).toHaveBeenCalledWith("mail", {
        command: "npx mail",
        url: "",
        env: { USER: "", KEY: "k-1" },
        headers: {},
      }),
    );
    const item = await screen.findByRole("listitem", { name: "mail" });
    fireEvent.click(within(item).getByRole("button", { name: "Delete mail" }));
    expect(client.removeMcpServer).not.toHaveBeenCalled();
    fireEvent.click(within(item).getByRole("button", { name: "Confirm delete mail" }));
    await waitFor(() => expect(screen.queryByRole("listitem", { name: "mail" })).toBeNull());
    expect(onRulesChanged).toHaveBeenCalledTimes(2);
  });
});
