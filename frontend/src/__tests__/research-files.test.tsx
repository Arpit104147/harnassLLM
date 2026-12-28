import { act, fireEvent, render, renderHook, screen, within } from "@testing-library/react";
import { useRef } from "react";
import { describe, expect, it, vi } from "vitest";
import type { HarnassClient, Research, ResearchPart, SessionInfo } from "../api/client";
import { ResearchView } from "../features/research/ResearchView";
import { partLabel } from "../features/research/report";
import { useResearch } from "../state/useResearch";
import type { RunTurn } from "../state/useTurns";

const attached = (id: string, name: string) => ({
  id, name, kind: "text" as const, mime: "text/plain", size: 1, path: "", pages: 0, tokens: 1, use: "parts" as const,
});
const part: ResearchPart = {
  id: "p1", question: "How tall is it?", status: "done", way: "files", why: "From your files", pages: 0,
  facts: [{ text: "It is 330 m tall.", source: 1, quote: "330 metres", confirmed_by: [], column: "" }],
  dropped: 0, text: "It is 330 m tall [1].", kind: "look_up", result: "", assumed: [],
};
const research: Research = {
  id: "r", session_id: "s1", question: "How tall is it?", web: "never", depth: "short", aim: "find", problem: null,
  status: "done", gaps: [], parts: [part],
  sources: [
    { n: 1, url: "file:a#lines 1–4", title: "tower.md", site: "lines 1–4", kind: "file", date: "", authors: [], year: "", venue: "", doi: "", passages: ["330 metres tall"] },
  ],
  files: [attached("a", "tower.md"), attached("b", "bread.md")], next: [], summary: "", answer: "It is 330 m tall [1].", note: "",
  worked_seconds: 1, more_seconds: 0, created_at: "", updated_at: "",
};

describe("own files in a research", () => {
  it("says that a part comes from them", () => {
    expect(partLabel(part)).toBe("Your files: 1 fact kept");
    expect(partLabel({ ...part, status: "reading" })).toBe("Reading your files");
  });

  it("lists them, and links no file to the web", () => {
    render(<ResearchView research={research} running={false} onContinue={vi.fn()} onFinish={vi.fn()} />);
    const files = screen.getByRole("region", { name: "Your files" });
    expect(within(files).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "tower.md · used",
      "bread.md · nothing found",
    ]);
    expect(screen.queryByRole("link")).toBeNull();
    fireEvent.click(screen.getAllByRole("button", { name: "Source 1" })[0]);
    expect(screen.getByRole("dialog")).toHaveTextContent("330 metres tall");
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("uploads them first and starts the research with their ids", async () => {
    const api = {
      addAttachment: vi.fn().mockResolvedValue(attached("a", "tower.md")),
      startResearch: vi.fn().mockResolvedValue(undefined),
      getResearch: vi.fn().mockResolvedValue(null),
    };
    const session = { id: "s1", research: true } as SessionInfo;
    const runTurn: RunTurn = async (_question, work) => {
      await work({
        api: api as unknown as HarnassClient, session, contextLength: undefined, signal: new AbortController().signal,
        onEvent: vi.fn(), changeQuestion: vi.fn(),
      });
      return null;
    };
    const { result } = renderHook(() => {
      const now = useRef({ client: api as unknown as HarnassClient, activeSession: session });
      return useResearch({ now, sessionId: null, live: false, runTurn, report: vi.fn(), reloadChat: vi.fn() });
    });
    await act(async () => void (await result.current.start("How tall?", [new File(["x"], "tower.md", { type: "text/markdown" })])));
    expect(api.startResearch.mock.calls[0][1]).toMatchObject({ question: "How tall?", files: ["a"] });
  });
});
