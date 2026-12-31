import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DetailsPanel } from "../features/details/DetailsPanel";
import type { Harness } from "../state/useHarness";

function harness(usageExport: ReturnType<typeof vi.fn>, session: object | null = { id: "s_1", rollover_mode: "auto" }) {
  return {
    mode: "code",
    activeSession: session,
    settings: { rollover_mode: "auto", soft_token_cap: 100_000 },
    telemetry: null,
    modelContext: 16_384,
    longFrom: 12_288,
    live: null,
    notes: null,
    projectPrompts: null,
    spending: null,
    refreshInspector: vi.fn(),
    client: { usageExport },
  } as unknown as Harness;
}

function panel(h: Harness) {
  return render(<DetailsPanel h={h} tab="context" onSelectTab={vi.fn()} onClose={vi.fn()} />);
}

describe("Export usage", () => {
  afterEach(() => vi.restoreAllMocks());

  it("saves what the chat used as JSON or CSV", async () => {
    const made = vi.fn((_blob: Blob) => "blob:usage");
    Object.assign(URL, { createObjectURL: made, revokeObjectURL: vi.fn() });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const usageExport = vi.fn().mockResolvedValue("metric,value,source,note\n");
    panel(harness(usageExport));

    fireEvent.click(screen.getByRole("button", { name: "Export usage as CSV" }));
    await waitFor(() => expect(click).toHaveBeenCalled());
    expect(usageExport).toHaveBeenCalledWith("s_1", "csv");
    expect(made.mock.calls[0][0].type).toBe("text/csv;charset=utf-8");

    fireEvent.click(screen.getByRole("button", { name: "Export usage" }));
    await waitFor(() => expect(usageExport).toHaveBeenLastCalledWith("s_1", "json"));
  });

  it("says when it did not work, and waits for a chat", async () => {
    const usageExport = vi.fn().mockRejectedValue(new Error("down"));
    panel(harness(usageExport));
    fireEvent.click(screen.getByRole("button", { name: "Export usage" }));
    expect(await screen.findByText("The usage could not be saved. Try again.")).toBeTruthy();

    panel(harness(vi.fn(), null));
    expect(screen.getAllByRole("button", { name: "Export usage" }).at(-1)).toHaveProperty("disabled", true);
  });
});
