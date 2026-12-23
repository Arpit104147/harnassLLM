import { useCallback, useEffect, useRef, useState } from "react";
import type { HarnassClient, McpServer } from "../../api/client";

const LOOK_AGAIN_MS = 1500;

/** The MCP servers, kept up to date while they are on screen. They start and stop by themselves. */
export function useMcpServers(client: HarnassClient) {
  const [servers, setServers] = useState<McpServer[] | null>(null);
  const [error, setError] = useState("");
  // An answer from before the latest change is old and must not be shown
  const changes = useRef(0);
  const running = useRef(0);

  useEffect(() => {
    let closed = false;
    const look = async () => {
      if (running.current > 0) return;
      const before = changes.current;
      try {
        const next = await client.listMcpServers();
        if (!closed && before === changes.current) setServers(next);
      } catch (err) {
        if (!closed) setError(err instanceof Error ? err.message : String(err));
      }
    };
    void look();
    const timer = setInterval(() => void look(), LOOK_AGAIN_MS);
    return () => {
      closed = true;
      clearInterval(timer);
    };
  }, [client]);

  /** Change something and show the result. With `expected`, it is on screen right away. */
  const change = useCallback(async (request: Promise<McpServer[]>, expected?: (now: McpServer[]) => McpServer[]) => {
    const mine = ++changes.current;
    running.current += 1;
    setError("");
    if (expected) setServers((now) => now && expected(now));
    try {
      const next = await request;
      if (mine === changes.current) setServers(next);
      return next;
    } finally {
      running.current -= 1;
    }
  }, []);

  return { servers, error, setError, change };
}
