import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { BrowserState } from "../api/client";
import { DetailsPanel } from "../features/details/DetailsPanel";
import type { Harness } from "../state/useHarness";

const STATE: BrowserState = {
  available: true,
  enabled: true,
  running: true,
  tabs: [{ title: "My game", url: "index.html", current: true }],
  steps: [
    { number: 1, action: "open", detail: "index.html", ok: true, said: 'Page: "My game" index.html', screenshot_id: "", at: 1 },
    { number: 2, action: "click", detail: "#start", ok: false, said: "", screenshot_id: "", at: 2 },
    { number: 3, action: "screenshot", detail: "", ok: true, said: "Screenshot of the page, attached.", screenshot_id: "abc123abc123", at: 3 },
  ],
  screenshot_id: "abc123abc123",
  console: ["exception: ReferenceError: missing is not defined (game.js line 3)"],
  checks: ["PASSED: document.title === 'My game'"],
  network: ["failed gone.js: net::ERR_FILE_NOT_FOUND"],
  verdict: "Checked in the browser: 1 problem\n- request failed gone.js: net::ERR_FILE_NOT_FOUND",
};

function harness(state: BrowserState) {
  const closeBrowser = vi.fn(async () => ({ ...state, running: false, tabs: [] }));
  const readAttachment = vi.fn(async () => new Blob(["png"], { type: "image/png" }));
  const h = {
    mode: "code",
    activeSession: { id: "s", workspace_root: "/w" },
    client: { browserState: vi.fn(async () => state), closeBrowser, readAttachment },
    refreshInspector: () => {},
  } as unknown as Harness;
  return { h, closeBrowser, readAttachment };
}

describe("the Browser tab", () => {
  it("shows what the model did, the last step first, with the console, the checks and the latest picture", async () => {
    URL.createObjectURL = vi.fn(() => "blob:shot");
    URL.revokeObjectURL = vi.fn();
    const { h, readAttachment } = harness(STATE);
    render(<DetailsPanel h={h} tab="browser" onSelectTab={() => {}} onClose={() => {}} />);
    expect(await screen.findByText("The browser is open")).toBeInTheDocument();
    const did = within(screen.getByRole("region", { name: "What the model did" }));
    expect(did.getAllByRole("listitem").map((item) => item.querySelector("strong")?.textContent)).toEqual([
      "screenshot",
      "click",
      "open",
    ]);
    expect(did.getByText("failed")).toBeInTheDocument();
    expect(screen.getByText(/ReferenceError: missing is not defined/)).toBeInTheDocument();
    expect(screen.getByText("PASSED: document.title === 'My game'")).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Failed requests" })).getByText(/gone\.js/)).toBeInTheDocument();
    const verdict = within(screen.getByRole("region", { name: "Checks of finished work" }));
    expect(verdict.getByText(/Checked in the browser: 1 problem/)).toHaveClass("browser-failed");
    expect(await screen.findByAltText("The latest screenshot of the browser")).toHaveAttribute("src", "blob:shot");
    expect(readAttachment).toHaveBeenCalledWith("s", "abc123abc123");
  });

  it("shows a check in red only when something is wrong, whatever a page prints", async () => {
    const verdict = "Checked in the browser: nothing that is surely wrong\n- error: Warning: no problem";
    const { h } = harness({ ...STATE, verdict });
    render(<DetailsPanel h={h} tab="browser" onSelectTab={() => {}} onClose={() => {}} />);
    expect(await screen.findByText(/nothing that is surely wrong/)).not.toHaveClass("browser-failed");
  });

  it("closes the browser with a named button", async () => {
    const { h, closeBrowser } = harness(STATE);
    render(<DetailsPanel h={h} tab="browser" onSelectTab={() => {}} onClose={() => {}} />);
    fireEvent.click(await screen.findByRole("button", { name: "Close the browser" }));
    await waitFor(() => expect(closeBrowser).toHaveBeenCalledWith("s"));
    expect(await screen.findByText("No browser is open")).toBeInTheDocument();
  });

  it("says how to switch it on, and is a tab of the rail", async () => {
    const { h } = harness({ ...STATE, enabled: false, running: false, steps: [], tabs: [], console: [], checks: [], screenshot_id: "" });
    const chosen = vi.fn();
    render(<DetailsPanel h={h} tab="browser" onSelectTab={chosen} onClose={() => {}} />);
    expect(await screen.findByText(/Switch it on in Settings/)).toBeInTheDocument();
    expect(screen.getByText("Nothing yet.")).toBeInTheDocument();
    const tab = screen.getByRole("tab", { name: "Browser" });
    expect(tab).toHaveAttribute("aria-selected", "true");
    tab.focus();
    fireEvent.keyDown(tab, { key: "ArrowUp" });
    expect(chosen).toHaveBeenCalledWith("servers");
  });
});
