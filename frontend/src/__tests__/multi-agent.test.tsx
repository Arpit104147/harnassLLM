import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { MultiAgentSettings } from "../api/agents";
import type { HarnassClient } from "../api/client";
import { readTasks } from "../features/job/AgentsPanel";
import { AgentsPage } from "../features/settings/AgentsPage";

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
