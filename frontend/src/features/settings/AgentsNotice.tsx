import { X } from "lucide-react";
import { useEffect, useState } from "react";
import { AGENTS_CHANGED } from "../../api/agents";
import type { HarnassClient } from "../../api/client";

const SEEN = "harnass_agents_seen";
const LOOK_MS = 15_000;

/** A plain line whenever Multi-Agent Mode was turned on, and at the start when agents left work that was not merged. */
export function AgentsNotice({ client, onOpen }: { client: HarnassClient | null; onOpen: () => void }) {
  const [since, setSince] = useState("");
  const [left, setLeft] = useState(0);
  const [seen, setSeen] = useState(() => window.localStorage.getItem(SEEN) ?? "");

  useEffect(() => {
    if (!client?.getMultiAgent) return;
    // Asked again and again, because it must also show when somebody else than this window has turned it on
    const look = () => {
      if (document.visibilityState === "hidden") return;
      client.getMultiAgent().then((s) => setSince(s.multi_agent_enabled ? s.multi_agent_confirmed : ""), () => undefined);
    };
    look();
    client.keptAgentWork?.().then((work) => setLeft(work.length), () => undefined);
    const timer = window.setInterval(look, LOOK_MS);
    window.addEventListener(AGENTS_CHANGED, look);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener(AGENTS_CHANGED, look);
    };
  }, [client]);

  const line = (text: string, onDismiss: () => void) => (
    <div className="banner plain" role="status">
      <span>{text}</span>
      <button type="button" className="btn small" onClick={onOpen}>
        Show
      </button>
      <button type="button" className="ghost-btn" aria-label="Dismiss" onClick={onDismiss}>
        <X size={15} />
      </button>
    </div>
  );
  return (
    <>
      {since &&
        since !== seen &&
        line(`Multi-Agent Mode was turned on (${new Date(since).toLocaleString()}). Agents can use your API credit.`, () => {
          window.localStorage.setItem(SEEN, since);
          setSeen(since);
        })}
      {left > 0 &&
        line(`${left === 1 ? "An agent" : `${left} agents`} left work that was not merged. You can keep or discard it.`, () => setLeft(0))}
    </>
  );
}
