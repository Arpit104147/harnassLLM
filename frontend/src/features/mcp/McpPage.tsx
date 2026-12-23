import { useState } from "react";
import { Plus } from "lucide-react";
import type { HarnassClient, McpServer } from "../../api/client";
import { McpForm } from "./McpForm";
import { McpServerItem, tickedTokens } from "./McpServerItem";
import { useMcpServers } from "./useMcpServers";

/** Extra tools from other programs: add servers, switch them on, and tick what the model may use. */
export function McpPage({ client, onRulesChanged }: { client: HarnassClient; onRulesChanged: () => void }) {
  const { servers, error, setError, change } = useMcpServers(client);
  const [open, setOpen] = useState("");
  const [form, setForm] = useState<McpServer | "new" | null>(null);

  /** For changes that are done with one click. What goes wrong is shown above the list. */
  const quickly = (...args: Parameters<typeof change>) =>
    change(...args).then(
      () => undefined,
      (err: unknown) => setError(err instanceof Error ? err.message : String(err)),
    );
  const update = (name: string, patch: (server: McpServer) => Partial<McpServer>) => (now: McpServer[]) =>
    now.map((server) => (server.name === name ? { ...server, ...patch(server) } : server));

  if (form) {
    return (
      <McpForm
        server={form === "new" ? null : form}
        onAdd={async (text) => {
          const next = await change(client.addMcpServers(text));
          setOpen(next.at(-1)?.name ?? "");
          setForm(null);
        }}
        onChange={async (parts) => {
          if (form !== "new") await change(client.changeMcpServer(form.name, parts));
          onRulesChanged();
          setForm(null);
        }}
        onClose={() => setForm(null)}
      />
    );
  }

  const cost = (servers ?? []).reduce((sum, s) => sum + (s.enabled ? tickedTokens(s) : 0), 0);
  const hasTools = servers?.some((s) => s.tools.length > 0);
  return (
    <>
      <p className="hint">
        MCP servers are programs, often made by others, that give the model more tools, such as looking into a
        calendar or a database. You are asked before the model uses one, except with full access.
      </p>
      {hasTools && (
        <p className="hint" role="status">
          {cost > 0 ? (
            <>
              The ticked tools have about <strong>{cost.toLocaleString()} tokens</strong>. The model reads them at
              the start of every new chat or session, so fewer tools mean faster answers.
            </>
          ) : (
            "No tool is ticked yet, so the model does not know them."
          )}{" "}
          A change counts from the next new chat or session.
        </p>
      )}
      {error && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}
      {servers && servers.length > 0 && (
        <ul className="plain-list mcp-servers">
          {servers.map((server) => (
            <McpServerItem
              key={server.name}
              server={server}
              open={open === server.name}
              onOpen={() => setOpen(open === server.name ? "" : server.name)}
              onSwitch={() => {
                const enabled = !server.enabled;
                if (enabled) setOpen(server.name);
                void quickly(
                  client.switchMcpServer(server.name, enabled),
                  update(server.name, () => ({ enabled, state: enabled ? "starting" : "off" })),
                );
              }}
              onRestart={() =>
                void quickly(
                  client.restartMcpServer(server.name),
                  update(server.name, () => ({ state: "starting" })),
                )
              }
              onTick={(names) =>
                void quickly(
                  client.tickMcpTools(server.name, names),
                  update(server.name, ({ tools }) => ({
                    tools: tools.map((tool) => ({ ...tool, ticked: names.includes(tool.name) })),
                  })),
                )
              }
              onEdit={() => setForm(server)}
              onRemove={async () => {
                await quickly(client.removeMcpServer(server.name));
                onRulesChanged();
              }}
            />
          ))}
        </ul>
      )}
      <div>
        <button type="button" className="btn" onClick={() => setForm("new")}>
          <Plus size={14} />
          Add a server
        </button>
      </div>
    </>
  );
}
