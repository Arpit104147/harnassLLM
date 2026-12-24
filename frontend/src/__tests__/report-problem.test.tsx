import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { HarnassClient } from "../api/client";
import { ErrorBoundary } from "../components/ErrorBoundary";
import { ReportProblem } from "../features/help/ReportProblem";
import { noteProblem, problems, watchForProblems } from "../utils/problems";

const writeText = vi.fn(async (_text: string) => {});
beforeEach(() => {
  writeText.mockReset().mockResolvedValue(undefined);
  Object.assign(navigator, { clipboard: { writeText } });
});
const details = () => screen.getByRole("textbox", { name: "Details for the report" });

describe("reporting a problem", () => {
  it("shows the text, lets the user change it, and copies exactly that", async () => {
    noteProblem("Shown to the user", "The model could not be loaded.");
    const problemReport = vi.fn(async () => ({ text: "harnassLLM 0.4.3", system: "Ubuntu 26.10, 33 GB & more" }));
    render(<ReportProblem client={{ problemReport } as unknown as HarnassClient} />);
    await waitFor(() => expect(details()).toHaveValue("harnassLLM 0.4.3"));
    expect(problemReport).toHaveBeenCalledWith([expect.stringMatching(/^[\d:]{8} Shown to the user: The model could not/)]);
    fireEvent.change(details(), { target: { value: "harnassLLM 0.4.3, and my own words" } });
    const link = screen.getByRole("link", { name: "Copy it and open the form" });
    const address = new URL(link.getAttribute("href")!);
    expect(address.origin + address.pathname).toBe("https://github.com/Arpit104147/harnassLLM/issues/new");
    expect(address.searchParams.get("template")).toBe("bug_report.yml");
    expect(address.searchParams.get("system")).toBe("Ubuntu 26.10, 33 GB & more");
    fireEvent.click(link);
    expect(await screen.findByText("Copied")).toBeInTheDocument();
    expect(writeText).toHaveBeenCalledWith("harnassLLM 0.4.3, and my own words");
    writeText.mockRejectedValueOnce(new Error("not allowed"));
    fireEvent.click(screen.getByRole("button", { name: "Only copy" }));
    expect(await screen.findByText("Mark the text and copy it with Ctrl+C.")).toBeInTheDocument();
  });

  it("still helps when the backend does not answer", async () => {
    const problemReport = vi.fn(async () => Promise.reject(new Error("not running")));
    render(<ReportProblem client={{ problemReport } as unknown as HarnassClient} />);
    await waitFor(() => expect((details() as HTMLTextAreaElement).value).toContain("The model could not be loaded."));
  });

  it("keeps the last mistakes of the window", () => {
    watchForProblems();
    window.dispatchEvent(new ErrorEvent("error", { error: new TypeError("x is undefined") }));
    expect(problems().at(-1)).toMatch(/Window: TypeError: x is undefined/);
    for (let n = 0; n < 15; n++) noteProblem("Test", `number ${n}`);
    expect(problems()).toHaveLength(10);
    expect(problems()[0]).toContain("number 5");
  });

  it("can be started from a part that crashed", () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const Broken = () => {
      throw new Error("no such list");
    };
    const onReport = vi.fn();
    const { unmount } = render(<ErrorBoundary title="The editor" onReport={onReport}><Broken /></ErrorBoundary>);
    fireEvent.click(screen.getByRole("button", { name: "Report it" }));
    expect(onReport).toHaveBeenCalled();
    expect(problems().at(-1)).toContain("The editor: Error: no such list");
    unmount();
    render(<ErrorBoundary title="The app"><Broken /></ErrorBoundary>);
    expect(screen.getByRole("link", { name: "Report it" })).toHaveAttribute("href", expect.stringContaining("bug_report"));
  });
});
