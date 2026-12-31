import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DetailsPanel } from "../features/details/DetailsPanel";
import { type Harness, useHarness } from "../state/useHarness";

const SAID = "Mutation testing: the tests caught 2 of 4 small mistakes, 2 went unnoticed by the 1 test that was run";
const LAST = {
  at: "2026-12-31T10:00:00+00:00", ran: true, said: SAID, outdated: false,
  unnoticed: [{ file: "people.py", line: 2, old: ">=", new: ">" }, { file: "people.py", line: 2, old: "18", new: "19" }],
};

function show(extra: Partial<Harness> & { file?: string; last?: unknown } = {}) {
  const { file = "people.py", last = null, ...more } = extra;
  const h = {
    mode: "code", activeSession: { id: "s1", workspace_root: "/w" }, timeline: [], live: null, settings: { mutation_max_seconds: 300 },
    snapshots: [{ step_id: 1, target_path: `/w/${file}`, created_new: false }],
    client: { getSmallMistakes: vi.fn().mockResolvedValue(last) },
    refreshInspector: vi.fn(), trySmallMistakes: vi.fn(), stop: vi.fn(), ...more,
  } as unknown as Harness;
  const onOpenFile = vi.fn();
  const panel = (now: Harness) => <DetailsPanel h={now} tab="changes" onSelectTab={vi.fn()} onClose={vi.fn()} onOpenFile={onOpenFile} />;
  const { rerender } = render(panel(h));
  return { h, onOpenFile, change: (next: object) => rerender(panel({ ...h, ...next } as Harness)) };
}

/** What of an answer in progress the panel reads */
const live = (extra: object) => ({ live: { answer: { parts: [] }, ...extra } });

describe("the button that tries small mistakes", () => {
  it("is there where the chat has changed code, and says what it does", async () => {
    const { h } = show();
    const button = await screen.findByRole("button", { name: "Try small mistakes now" });
    expect(button).toHaveAccessibleDescription(/copy of the code that this chat has changed.*Your own files stay as they are\. It can take 5 minutes\./);
    fireEvent.click(button);
    expect(h.trySmallMistakes).toHaveBeenCalledOnce();
  });

  it.each(["style.css", "main.go", "README.md"])("is not there for %s", (file) => {
    show({ file });
    expect(screen.getByText("1 file changed")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try small mistakes now" })).toBeNull();
  });

  it("waits while the chat answers, shows how far it is, and can be stopped", async () => {
    const { h, change } = show({ last: LAST });
    expect(await screen.findByText(SAID)).toBeInTheDocument();
    change(live({ stage: "writing" }));
    expect(screen.getByRole("button", { name: "Try small mistakes now" })).toBeDisabled();
    change(live({ stage: "app", mistakes: true, label: "Mutation testing: 3 of 20" }));
    const section = screen.getByRole("region", { name: "Test the tests" });
    expect(section).toHaveTextContent("Mutation testing: 3 of 20");
    expect(screen.queryByText(SAID)).toBeNull(); // the result of before
    fireEvent.click(within(section).getByRole("button", { name: "Stop" }));
    expect(h.stop).toHaveBeenCalledOnce();
    change(live({ stage: "approval", mistakes: true, permissionPrompt: {} }));
    expect(section).toHaveTextContent("Waiting for your answer in the chat");
    change({ live: null });
    expect(await screen.findByText(SAID)).toBeInTheDocument();
    expect(h.client!.getSmallMistakes).toHaveBeenCalledTimes(3); // at first, and whenever the chat begins or ends something
  });

  it("names every mistake that no test noticed, with its place, and says when the files have changed since", async () => {
    const { onOpenFile, change } = show({ last: LAST });
    const list = await screen.findByRole("list", { name: "No test noticed these" });
    expect(within(list).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "people.py line 2: >= became >", "people.py line 2: 18 became 19",
    ]);
    fireEvent.click(within(list).getAllByRole("button")[0]);
    expect(onOpenFile).toHaveBeenCalledWith("people.py");
    expect(screen.queryByText(/have changed since/)).toBeNull();
    change({ client: { getSmallMistakes: async () => ({ ...LAST, outdated: true }) } });
    expect(await screen.findByText(/The files have changed since then\./)).toBeInTheDocument();
  });
});

describe("a run in the open chat", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    window.sessionStorage.removeItem("harnass_open");
  });

  it("shows its progress and result in the chat, and after Stop still waits for what was found", async () => {
    const session = { id: "s1", provider: "lm_studio", workspace_root: "/w", active_model_id: "m", chat_only: false };
    const replies: Record<string, unknown> = {
      "/sessions": [session], "/workspaces": { workspace_root: "/w", workspaces: ["/w"] }, "/settings": { soft_token_cap: 10_000 },
      "/sessions/s1/transcript": { messages: [] }, "/sessions/s1/job": null,
    };
    let send: ReadableStreamDefaultController<Uint8Array>;
    let given: AbortSignal | null | undefined;
    const asked: string[] = [];
    vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
      const path = new URL(url).pathname;
      if (init.method !== "POST") return Response.json(path in replies ? replies[path] : []);
      asked.push(path);
      if (!path.endsWith("/small-mistakes")) return Response.json({ aborted: true });
      given = init.signal;
      return new Response(new ReadableStream({ start: (controller) => void (send = controller) }));
    });
    const say = (type: string, data: object) =>
      act(async () => send.enqueue(new TextEncoder().encode(`event: ${type}\ndata: ${JSON.stringify(data)}\n\n`)));
    window.sessionStorage.setItem("harnass_open", session.id);
    const { result, unmount } = renderHook(useHarness);
    await waitFor(() => expect(result.current.activeSession?.id).toBe("s1"));
    let ended: Promise<unknown>;
    act(() => void (ended = result.current.trySmallMistakes()));
    await waitFor(() => expect(asked).toContain("/sessions/s1/small-mistakes"));
    await say("status", { stage: "small_mistakes", label: "Mutation testing: looking for the tests" });
    await say("status", { stage: "tests", label: "Mutation testing: 1 of 4" });
    expect(result.current.live).toMatchObject({ stage: "app", mistakes: true, label: "Mutation testing: 1 of 4" });

    await act(() => result.current.stop());
    expect(asked).toContain("/sessions/s1/abort");
    expect(given?.aborted).toBe(false); // the server ends the stream itself
    await say("test_check", { good: true, outcome: "not_checked", for_user: `${SAID}, 3 not tried: it was stopped` });
    await say("aborted", { reason: "cancelled_by_user" });
    await act(async () => {
      send.close();
      await ended;
    });
    expect(result.current.live).toBeNull();
    expect(result.current.timeline.map((entry) => (entry.kind === "divider" ? entry.text : entry.kind))).toEqual([
      `${SAID}, 3 not tried: it was stopped`, "assistant",
    ]);
    unmount();
  });
});
