import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { DevServerInfo } from "../api/v049";
import { ServersTab } from "../features/details/ServersTab";
import type { Harness } from "../state/useHarness";

const SERVER: DevServerInfo = {
  id: "srv_1", session_id: "s", command: "npm run dev", cwd: "/w", pid: 7, running: true, exit_code: null,
  url: "http://127.0.0.1:5173", port: 5173, port_taken: false, started_at: 1, log_lines: 2,
};

async function tab(servers: DevServerInfo[], ports: number[] = []) {
  let now = ports;
  const client = {
    listServers: vi.fn(async () => servers),
    allowedPorts: vi.fn(async () => ({ ports: now })),
    allowPort: vi.fn(async (_: string, port: number) => ({ ports: (now = [...now, port]) })),
    takeBackPort: vi.fn(async (_: string, port: number) => ({ ports: (now = now.filter((p) => p !== port)) })),
  };
  const h = { activeSession: { id: "s", workspace_root: "/w" }, client } as unknown as Harness;
  await act(async () => void render(<ServersTab h={h} onPreviewUrl={() => {}} />));
  return client;
}

describe("the Servers tab", () => {
  it("offers a page only for a server that runs and holds its port, and says the rest in words", async () => {
    await tab([
      SERVER,
      { ...SERVER, id: "srv_2", command: "npm run old", running: false, exit_code: 1 },
      { ...SERVER, id: "srv_3", command: "npm run lost", port: 3000, port_taken: true },
    ]);
    const card = (command: string) => within(screen.getByText(command).closest("li") as HTMLElement);
    expect(card("npm run dev").getByRole("button", { name: "Inspect" })).toBeInTheDocument();
    expect(card("npm run dev").getByRole("button", { name: "Preview" })).toBeInTheDocument();
    expect(card("npm run old").getByText("ended with code 1")).toBeInTheDocument();
    expect(card("npm run lost").getByText(/Another program answers at port 3000/)).toBeInTheDocument();
    for (const command of ["npm run old", "npm run lost"]) {
      expect(card(command).queryByRole("button", { name: "Inspect" })).toBeNull();
      expect(card(command).queryByRole("button", { name: "Preview" })).toBeNull();
      expect(card(command).getByRole("button", { name: "Restart server" })).toBeInTheDocument();
    }
  });

  it("allows a port for the project and takes it back, and says for whom and how long", async () => {
    const client = await tab([], [4000]);
    const own = within(screen.getByRole("region", { name: "Servers you started yourself" }));
    expect(own.getByText(/counts for all chats of this project, until you close the app/)).toBeInTheDocument();
    expect(own.getByText("Port 4000")).toBeInTheDocument();
    const field = own.getByRole("textbox", { name: "Port to allow" });
    const allow = own.getByRole("button", { name: "Allow" });
    for (const wrong of ["", "0", "65536", "web", "12.5"]) {
      fireEvent.change(field, { target: { value: wrong } });
      expect(allow).toBeDisabled();
      fireEvent.submit(field);
    }
    expect(client.allowPort).not.toHaveBeenCalled();

    fireEvent.change(field, { target: { value: "8080" } });
    fireEvent.submit(field); // the Enter key
    expect(await own.findByText("Port 8080")).toBeInTheDocument();
    expect(client.allowPort).toHaveBeenCalledWith("s", 8080);
    expect(field).toHaveValue("");

    fireEvent.click(own.getByRole("button", { name: "Take back port 8080" }));
    await waitFor(() => expect(own.queryByText("Port 8080")).toBeNull());
    expect(own.getByText("Port 4000")).toBeInTheDocument();
  });

  it("keeps the list and says what went wrong when a port cannot be allowed", async () => {
    const client = await tab([], [4000]);
    client.allowPort.mockRejectedValueOnce(new Error("The app does not answer."));
    fireEvent.change(screen.getByRole("textbox", { name: "Port to allow" }), { target: { value: "8080" } });
    fireEvent.click(screen.getByRole("button", { name: "Allow" }));
    expect(await screen.findByText("The app does not answer.")).toBeInTheDocument();
    expect(screen.getByText("Port 4000")).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Port to allow" })).toHaveValue("8080");
  });
});
