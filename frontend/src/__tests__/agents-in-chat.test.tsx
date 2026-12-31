import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { AGENTS_STARTED } from "../api/agents";
import { useHarness } from "../state/useHarness";

const session = {
  id: "s1", title: "Shop", workspace_root: "/shop", provider: "openai_compat", active_model_id: "cloud/openai/gpt-5",
  chat_only: false, research: false, terminal_mode: "accept_edits", reasoning_level: "medium",
};
const message = (id: number, role: string, content: string, name: string | null = null) => ({
  id, session_id: "s1", turn_index: 1, is_archived: false, message: { role, content, name },
});

let running: boolean;
let messages: ReturnType<typeof message>[];
let asked: { path: string; body?: unknown }[];

beforeEach(() => {
  [running, messages, asked] = [false, [message(1, "user", "Hi"), message(2, "assistant", "Hello.")], []];
  window.localStorage.clear();
  window.sessionStorage.setItem("harnass_open", "s1");
  const answers: Record<string, () => unknown> = {
    "/settings": () => ({ default_provider: "openai_compat", terminal_mode: "accept_edits" }),
    "/permissions/rules": () => [],
    "/sessions": () => [session],
    "/workspaces": () => ({ workspace_root: "/shop", workspaces: ["/shop"] }),
    "/skills": () => [],
    "/models": () => [{ model_id: session.active_model_id, provider: "openai_compat", is_loaded: true, context_length: 100_000, reasoning_levels: ["low", "medium", "high"] }],
    "/sessions/s1/transcript": () => ({ messages }),
    "/sessions/s1/snapshots": () => [],
    "/sessions/s1/scratch": () => ({ files: [] }),
    "/sessions/s1/job": () => null,
    "/sessions/s1/agents": () => ({ allowed: true, reason: "", running, run: null }),
    "/effort/suggest": () => ({ level: "high", note: "Suggested, because it is a large change." }),
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const { pathname } = new URL(url, "http://127.0.0.1");
      asked.push({ path: pathname, ...(init?.body ? { body: JSON.parse(String(init.body)) } : {}) });
      return new Response(JSON.stringify((answers[pathname] ?? (() => ({})))()), {
        status: 200, headers: { "Content-Type": "application/json" },
      });
    }),
  );
});
afterEach(() => {
  vi.unstubAllGlobals();
  window.sessionStorage.clear();
});

it("shows the result of the agents when they end, with no panel open, and asks for an effort for the open chat", async () => {
  const { result, unmount } = renderHook(() => useHarness());
  await waitFor(() => expect(result.current.timeline).toHaveLength(2));
  await waitFor(() => expect(asked.some((a) => a.path === "/sessions/s1/agents")).toBe(true));
  await waitFor(() => expect(result.current.model).not.toBeNull());
  messages = [...messages, message(3, "user", "Goal for the agents: Build it", "agents_goal"), message(4, "assistant", "[x]\n\n**Done.**", "agents_result")];
  const jobs = asked.filter((a) => a.path === "/sessions/s1/job").length;
  act(() => void window.dispatchEvent(new Event(AGENTS_STARTED)));
  await waitFor(() => expect(result.current.timeline).toHaveLength(3));
  expect(result.current.timeline[2]).toMatchObject({ agents: { goal: "Build it" } });
  expect(asked.filter((a) => a.path === "/sessions/s1/job").length).toBe(jobs + 1); // its tasks may be ticked now

  const signal = new AbortController().signal;
  expect(await result.current.suggestEffort("  ", signal)).toBeNull(); // nothing is asked for an empty message box
  expect(asked.some((a) => a.path === "/effort/suggest")).toBe(false);
  expect(await result.current.suggestEffort("Rewrite it", signal)).toMatchObject({ level: "high" });
  expect(asked.at(-1)?.body).toEqual({
    text: "Rewrite it", provider: "openai_compat", model_id: "cloud/openai/gpt-5", session_id: "s1", context_length: 100_000,
  });
  unmount();
});
