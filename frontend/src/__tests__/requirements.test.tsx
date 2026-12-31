import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Requirement } from "../api/client";
import { RequirementList, Requirements, STATUS_WORDS } from "../features/job/Requirements";
import type { Harness } from "../state/useHarness";

const aRequirement = (id: string, status: Requirement["status"], more: Partial<Requirement> = {}): Requirement => ({
  id,
  text: `Requirement ${id}`,
  about: "",
  status,
  method: "none",
  files: [],
  symbols: [],
  evidence: [],
  depends: [],
  concerns: [],
  ...more,
});

const ALL: Requirement[] = [
  aRequirement("R1", "verified", {
    method: "test",
    files: ["test_game.py"],
    evidence: [{ method: "test", text: "Test test_best_time_is_kept passed", passed: true }],
  }),
  aRequirement("R2", "failed", { evidence: [{ method: "test", text: "Test test_ball failed: assert 0 == 3", passed: false }] }),
  aRequirement("R3", "implemented", { evidence: [{ method: "code", text: "game.js: save(best)", passed: true }] }),
  aRequirement("R4", "pending", { concerns: ["the app found no line that does it"] }),
  aRequirement("R5", "unverified"),
  aRequirement("R6", "blocked", { depends: ["R2"] }),
];

afterEach(cleanup);

describe("the requirements of a task", () => {
  it("shows every status as a badge in plain words", () => {
    render(<RequirementList items={ALL} />);
    const list = screen.getByRole("region", { name: "What you asked for" });
    expect(within(list).getByText("1 of 6 verified")).toBeTruthy();
    const badges = ALL.map((item) => within(list).getByText(STATUS_WORDS[item.status][0]));
    expect(badges.map((b) => b.className)).toEqual(ALL.map((item) => `req-badge ${item.status}`));
    expect(badges[2].getAttribute("title")).toContain("nothing the app ran has shown that it works");
  });

  it("shows what showed it when a line is opened, also with the keyboard", () => {
    render(<RequirementList items={ALL} />);
    const first = screen.getByText("Requirement R1").closest("summary")!;
    expect(first.getAttribute("aria-label")).toBe("R1: Requirement R1. Verified");
    const details = first.closest("details")!;
    expect(details.open).toBe(false);
    first.focus();
    expect(document.activeElement).toBe(first);
    fireEvent.click(first);
    expect(details.open).toBe(true);
    const shown = within(details).getByRole("list", { name: "What showed it" });
    expect(shown.textContent).toBe("Test: Test test_best_time_is_kept passed");
    expect(within(details).getByText("test_game.py")).toBeTruthy();
    const failed = screen.getByText("Requirement R2").closest("details")!;
    expect(within(failed).getByText("assert 0 == 3", { exact: false }).closest("li")!.className).toBe("error-text");
    expect(within(screen.getByText("Requirement R6").closest("details")!).getByText("Waits for R2")).toBeTruthy();
    expect(within(screen.getByText("Requirement R4").closest("details")!).getByText("the app found no line that does it")).toBeTruthy();
  });

  it("loads the list of the chat, and shows nothing without one", async () => {
    const getRequirements = vi.fn(async (id: string) => ({ items: id === "s1" ? ALL.slice(0, 2) : [] }));
    const h = (id: string) =>
      ({ client: { getRequirements }, activeSession: { id }, live: null, job: { current: null } }) as unknown as Harness;
    const { rerender, container } = render(<Requirements h={h("s1")} />);
    await waitFor(() => expect(screen.getByText("Requirement R2")).toBeTruthy());
    expect(getRequirements).toHaveBeenCalledWith("s1");
    rerender(<Requirements h={h("s2")} />);
    await waitFor(() => expect(container.textContent).toBe(""));
  });
});
