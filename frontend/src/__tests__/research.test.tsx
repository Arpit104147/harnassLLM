import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { useRef } from "react";
import { describe, expect, it, vi } from "vitest";
import type { HarnassClient, SessionInfo, SseEvent, StoredMessage } from "../api/client";
import { ResearchView } from "../features/research/ResearchView";
import { followUps, linkSources, markQuotes, partLabel } from "../features/research/report";
import type { ResearchPart as Part, Research } from "../api/client";
import { buildTimeline } from "../state/timeline";
import { useResearch } from "../state/useResearch";
import type { RunTurn } from "../state/useTurns";

const aPart = (patch: Partial<Part>): Part => ({
  id: "p1", question: "What is it?", status: "open", way: "", why: "", pages: 0, facts: [], dropped: 0, text: "",
  kind: "look_up", result: "", assumed: [],
  ...patch,
});
const WEB = aPart({
  id: "p2", question: "Where is it used?", status: "done", way: "web", why: "The answers differ", pages: 3, dropped: 1,
  facts: [{ text: "Used in databases", source: 1, quote: "used by   most databases", confirmed_by: [], column: "" }],
  text: "Databases use it [1].",
});
const aResearch = (patch: Partial<Research> = {}): Research => ({
  id: "r1", session_id: "s1", question: "How does a tree stay balanced?", web: "auto", depth: "short", aim: "find", problem: null, summary: "",
  status: "paused", gaps: [], parts: [aPart({ status: "done", way: "knows", why: "3 of 3 answers agree", text: "It rotates." }), WEB],
  sources: [
    { n: 1, url: "https://example.org/trees", title: "Trees", site: "example.org", kind: "web", date: "", authors: [], year: "", venue: "", doi: "", passages: ["B-trees are used by most\ndatabases."] },
  ],
  files: [], next: [], answer: "", note: "", worked_seconds: 3, more_seconds: 0, created_at: "", updated_at: "", ...patch,
});

describe("what the research says", () => {
  it("labels how each part was answered", () => {
    expect(partLabel(aResearch().parts[0])).toBe("Model knows it, 3 of 3 answers agree");
    expect(partLabel(WEB)).toBe("Web: 3 pages read, 1 fact kept, 1 dropped");
    expect(partLabel({ ...WEB, pages: 0 })).toBe("Model knows it, and a search says the same");
    expect(partLabel(aPart({ status: "searching", way: "knows" }))).toBe("Checking it with one search");
    expect(partLabel(aPart({ status: "searching", why: "The answers differ" }))).toBe(
      "The answers differ, so it searches the web",
    );
    expect(partLabel(aPart({ status: "not_found" }))).toBe("Not found");
  });

  it("links known source numbers only, and leaves code alone", () => {
    expect(linkSources("Yes [1][7], see `a[1]`.", new Set([1]))).toBe("Yes [1](#source-1)[7], see `a[1]`.");
  });

  it("marks a quote although the line breaks differ", () => {
    const marked = markQuotes("B-trees are used by most\ndatabases.", ["used by   most databases"]);
    expect(marked.filter((p) => p.marked).map((p) => p.text)).toEqual(["used by most\ndatabases"]);
  });

  it("shows the question and the report as the research, not as messages", () => {
    const row = (id: number, role: "user" | "assistant", content: string, name?: string) =>
      ({ id, is_archived: false, message: { role, content, name } }) as unknown as StoredMessage;
    const timeline = buildTimeline([
      row(1, "user", "Q"),
      row(2, "assistant", "The report", "research_report"),
      row(3, "user", "And then?"),
      row(4, "assistant", "Then."),
    ]);
    expect(followUps(timeline, "Q").map((e) => e.id)).toEqual(["m_3", "m_4"]);
    expect(timeline).toHaveLength(4); // the saved file of the conversation still has all of it
  });
});

describe("the report", () => {
  const view = (research: Research, running = false) => {
    const onContinue = vi.fn();
    const onFinish = vi.fn();
    render(<ResearchView research={research} running={running} onContinue={onContinue} onFinish={onFinish} />);
    return { onContinue, onFinish };
  };

  it("shows when a page was last changed, if the page says so", () => {
    const [page] = aResearch().sources;
    view(aResearch({ sources: [{ ...page, date: "2026-07-15" }] }));
    const listed = screen.getByRole("region", { name: "Sources" });
    expect(listed).toHaveTextContent("example.org · 15 Jul 2026");
    fireEvent.click(within(listed).getByRole("button", { name: "Source 1" }));
    expect(screen.getByRole("dialog", { name: "Source 1: Trees" })).toHaveTextContent("1 · example.org · 15 Jul 2026");
  });

  it("opens the passage of a source and closes it with Escape", async () => {
    view(aResearch());
    const number = within(screen.getByRole("region", { name: "Where is it used?" })).getByRole("button", { name: "Source 1" });
    fireEvent.click(number);
    const panel = screen.getByRole("dialog", { name: "Source 1: Trees" });
    expect(panel.querySelector("mark")).toHaveTextContent("used by most databases");
    expect(within(panel).getByRole("link", { name: "Open the page" })).toHaveAttribute("href", "https://example.org/trees");
    fireEvent.keyDown(panel, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(number).toHaveFocus();
  });

  it("says which part nothing checked, and offers to go on", () => {
    const { onContinue, onFinish } = view(aResearch());
    expect(within(screen.getByRole("region", { name: "What is it?" })).getByText("From the model, not checked")).toBeVisible();
    expect(screen.getByRole("status")).toHaveTextContent("The research is paused.");
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    fireEvent.click(screen.getByRole("button", { name: "Finish with what is there" }));
    expect(onContinue).toHaveBeenCalled();
    expect(onFinish).toHaveBeenCalled();
  });

  it("has no buttons while it runs", () => {
    view(aResearch({ status: "running" }), true);
    expect(screen.queryByRole("button", { name: "Continue" })).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent("2 of 2 parts done.");
  });
});

describe("useResearch", () => {
  it("follows the events of a research and reads the report when it is done", async () => {
    let saved: Research | null = null;
    const startResearch = vi.fn(async (_id: string, _body: object, onEvent: (ev: SseEvent) => void) => {
      saved = aResearch({ status: "done", answer: "Rotations [1]." });
      onEvent({ type: "research", data: saved });
    });
    const client = { getResearch: vi.fn(async () => saved), startResearch } as unknown as HarnassClient;
    const session = { id: "s1", research: true } as unknown as SessionInfo;
    const runTurn: RunTurn = async (_question, ask) => {
      await ask({ api: client, session, contextLength: 4096, signal: new AbortController().signal, onEvent: () => {}, changeQuestion: () => {} });
      return null;
    };
    const reloadChat = vi.fn(async () => {});
    const report = vi.fn(); // the same between renders, as in the app
    const { result } = renderHook(() => {
      const now = useRef({ client, activeSession: session });
      return useResearch({ now, sessionId: "s1", live: false, runTurn, report, reloadChat });
    });

    act(() => result.current.setChoices({ aim: "auto", web: "never", depth: "thorough" }));
    await act(() => result.current.start("How?"));

    expect(startResearch.mock.calls[0][1]).toEqual({
      question: "How?", aim: "auto", web: "never", depth: "thorough", engine_context_length: 4096,
    });
    await waitFor(() => expect(result.current.current?.answer).toBe("Rotations [1]."));
    expect(reloadChat).toHaveBeenCalledWith("s1");
  });
});

it("shows each idea with its state in words, and starts the next question on a click", () => {
  const onNext = vi.fn();
  const research = aResearch({
    aim: "discover",
    status: "done",
    parts: [aPart({ id: "i1", kind: "idea", question: "Use black sand.", status: "done", result: "Nothing found", text: "Searched for: black sand" })],
    next: ["What speaks against this idea: Use black sand?"],
  });
  render(<ResearchView research={research} running={false} onContinue={vi.fn()} onFinish={vi.fn()} onNext={onNext} />);
  expect(screen.getByText("Nothing found")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "What speaks against this idea: Use black sand?" }));
  expect(onNext).toHaveBeenCalledWith("What speaks against this idea: Use black sand?");
});
