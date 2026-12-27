import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Conversation } from "../features/conversation/Conversation";
import type { TimelineEntry, ToolItem } from "../state/timeline";
import { describeTool, describeTools } from "../utils/describe";

const step = (name: string, args: object, output = ""): ToolItem =>
  ({ call: { id: name, name, arguments: args }, result: { ok: true, output } }) as unknown as ToolItem;
const DRAWN = "Total 455\n\nCharts saved:\n![sales.svg](attachment:af2af80457c3)\n![by month.svg](attachment:0b1c2d3e4f5a)";

beforeEach(() => {
  URL.createObjectURL = vi.fn(() => "blob:chart");
  URL.revokeObjectURL = vi.fn();
});

describe("charts from attached data", () => {
  it("are shown once each, also when the model repeats them", async () => {
    const loadAttachment = vi.fn(async () => new Blob(["<svg/>"]));
    const timeline = (text: string) =>
      [
        { kind: "user", id: "u", text: "draw it", attachments: [] },
        {
          kind: "assistant",
          id: "a",
          notices: [],
          parts: [{ kind: "tools", items: [step("analyze", { code: "x", title: "Sales" }, DRAWN)] }, { kind: "text", text }],
        },
      ] as unknown as TimelineEntry[];
    const shown = (text: string) => (
      <Conversation
        timeline={timeline(text)}
        live={null}
        project="/p"
        canRewrite={false}
        actions={{ loadAttachment } as never}
        empty={null}
      />
    );
    const { rerender } = render(shown("Here."));
    await waitFor(() => expect(screen.getAllByRole("img").map((i) => i.getAttribute("alt"))).toEqual(["sales.svg", "by month.svg"]));
    rerender(shown("Here it is: ![sales.svg](attachment:af2af80457c3) as you wanted."));
    expect(await screen.findByText(/as you wanted/)).toBeInTheDocument();
    expect(screen.getAllByRole("img")).toHaveLength(2);
    expect(screen.queryByRole("link", { name: "sales.svg" })).toBeNull();
    expect(loadAttachment).toHaveBeenCalledTimes(2);
  });
});

describe("the names of the newer steps", () => {
  it.each([
    [step("analyze", { code: "print(1)", title: "Sales by month" }), "Work with the data in Python: Sales by month"],
    [step("analyze", { code: "print(1)" }), "Work with the data in Python"],
    [step("server_start", { command: "npm run dev" }), "Start the server npm run dev"],
    [step("inspect_page", { url: "http://localhost:5173" }), "Look at the page http://localhost:5173"],
  ])("%#: %s", (item, words) => expect(describeTool(item)).toBe(words));

  it("are said in one line", () =>
    expect(describeTools([step("server_start", {}), step("inspect_page", {}), step("analyze", {})])).toBe(
      "Started 1 server, looked at the page, worked with the data in Python",
    ));
});
