import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ChatTitle } from "../features/conversation/ChatTitle";
import { CommandRunnerContext, Markdown } from "../features/conversation/Markdown";
import { ContextPopover } from "../features/details/ContextPopover";
import { DesignPage } from "../features/settings/DesignPage";
import {
  applyAppearance,
  getReadingWidth,
  getVisualEffects,
  LOOK_KEY,
  setReadingWidth,
  setVisualEffects,
} from "../utils/appearance";

describe("v0.4.6 appearance controls", () => {
  beforeEach(() => {
    window.localStorage.clear();
    document.documentElement.removeAttribute("data-visuals");
    document.documentElement.removeAttribute("data-width");
    document.documentElement.removeAttribute("data-contrast");
  });

  it("defaults visual effects on and reading width standard, then persists toggles", () => {
    applyAppearance();
    expect(getVisualEffects()).toBe(true);
    expect(getReadingWidth()).toBe("standard");
    expect(document.documentElement.getAttribute("data-visuals")).toBe("rich");
    expect(document.documentElement.getAttribute("data-width")).toBe("standard");

    setVisualEffects(false);
    setReadingWidth("wide");
    expect(document.documentElement.getAttribute("data-visuals")).toBe("calm");
    expect(document.documentElement.getAttribute("data-width")).toBe("wide");
    expect(window.localStorage.getItem("harnass_visual_fx")).toBe("off");
    expect(window.localStorage.getItem("harnass_reading_width")).toBe("wide");
  });

  it("changes the design, the theme and the rest at once, and keeps them", () => {
    const page = document.documentElement;
    render(<DesignPage />);
    expect(screen.getByRole("radio", { name: "Rooms" })).toBeChecked();
    fireEvent.click(screen.getByRole("radio", { name: "Glass" }));
    expect(page).toHaveAttribute("data-look", "glass");
    expect(window.localStorage.getItem(LOOK_KEY)).toBe("glass");
    // All eight belong together, so the arrow keys go through them
    const designs = within(screen.getByRole("group", { name: "Design" })).getAllByRole("radio");
    expect(designs.map((d) => d.getAttribute("aria-label"))).toEqual(
      ["Rooms", "Glass", "Block", "Blueprint", "Paper", "Journal", "Graphite", "Terminal"],
    );
    expect(screen.getByRole("radio", { name: "Journal" })).toHaveAccessibleDescription("The letters of a book");

    fireEvent.click(screen.getByRole("radio", { name: "Dark" }));
    expect(page).toHaveAttribute("data-theme", "dark");
    fireEvent.click(screen.getByRole("radio", { name: "Like the computer" }));
    expect(page).toHaveAttribute("data-theme", "light"); // what the test computer says

    const sizes = screen.getByRole("radiogroup", { name: "Text size" });
    fireEvent.click(within(sizes).getByRole("radio", { name: "Large" }));
    expect(page).toHaveAttribute("data-size", "large");
    fireEvent.click(screen.getByRole("radio", { name: "Wide" }));
    expect(page).toHaveAttribute("data-width", "wide");
    fireEvent.click(screen.getByRole("switch", { name: "Animations" }));
    expect(page).toHaveAttribute("data-visuals", "calm");
    fireEvent.click(screen.getByRole("switch", { name: "High contrast" }));
    expect(page).toHaveAttribute("data-contrast", "high");
    fireEvent.click(screen.getByRole("switch", { name: "High contrast" }));
    expect(page).not.toHaveAttribute("data-contrast");
  });

  it("falls back to Rooms when the saved design is not known", () => {
    window.localStorage.setItem(LOOK_KEY, "disco");
    applyAppearance();
    expect(document.documentElement).toHaveAttribute("data-look", "rooms");
  });
});

describe("v0.4.6 ChatTitle click-to-rename", () => {
  it("commits trimmed rename on Enter and cancels on Escape", () => {
    const onRename = vi.fn();
    render(<ChatTitle title="Old title" editable onRename={onRename} />);
    fireEvent.click(screen.getByRole("button", { name: "Rename chat: Old title" }));
    const input = screen.getByRole("textbox", { name: "Chat title" });
    fireEvent.change(input, { target: { value: "New title" } });
    fireEvent.keyDown(input, { key: "Escape" });
    expect(onRename).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Rename chat: Old title" }));
    const input2 = screen.getByRole("textbox", { name: "Chat title" });
    fireEvent.change(input2, { target: { value: "  Updated title  " } });
    fireEvent.keyDown(input2, { key: "Enter" });
    expect(onRename).toHaveBeenCalledWith("Updated title");
  });

  it("renders short titles inside .topbar-title-text", () => {
    render(<ChatTitle title="Gemma" editable onRename={vi.fn()} />);
    const text = document.querySelector(".topbar-title-text");
    expect(text).not.toBeNull();
    expect(text?.textContent).toBe("Gemma");
  });
});

describe("v0.4.6 collapsible and copyable inline command output", () => {
  it("auto-collapses long output, expands on click, and copies full output", async () => {
    const longOutput = Array.from({ length: 20 }, (_, i) => `Line ${i + 1}`).join("\n");
    const run = vi.fn(async () => ({
      needs_confirmation: false,
      risk: "safe" as const,
      reason: "",
      ok: true,
      output: longOutput,
      error: "",
    }));
    const writeText = vi.fn(async () => {});
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });
    render(
      <CommandRunnerContext.Provider value={{ run }}>
        <Markdown text={"```bash\nlscpu\n```"} />
      </CommandRunnerContext.Provider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Run lscpu" }));
    await waitFor(() => expect(screen.getByText("20 lines")).toBeInTheDocument());
    expect(screen.getByText("OK")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show all 20 lines" })).toBeInTheDocument();
    expect(screen.queryByText(/Line 20/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Copy output" }));
    expect(writeText).toHaveBeenCalledWith(longOutput);

    fireEvent.click(screen.getByRole("button", { name: "Show all 20 lines" }));
    expect(screen.getByText(/Line 20/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Collapse" })).toBeInTheDocument();
  });
});

describe("v0.4.6 ContextPopover", () => {
  it("renders slice breakdown, closes on Escape, and opens full details", () => {
    const onClose = vi.fn();
    const onDetails = vi.fn();
    const anchor = { current: document.createElement("button") };
    render(
      <ContextPopover
        limit={10_000}
        anchor={anchor}
        open
        onClose={onClose}
        onDetails={onDetails}
        telemetry={{
          provider: "llamacpp",
          active_model_id: "m",
          dialect: "generic",
          prompt_tokens: 1200,
          completion_tokens: 100,
          hot_tokens_estimate: 1200,
          soft_token_cap: 10000,
          engine_context_length: 16384,
          kv_cache_status: "Warm",
          context_breakdown: {
            system_tokens: 200,
            tools_tokens: 300,
            notes_tokens: 100,
            skills_tokens: 50,
            files_tokens: 150,
            history_tokens: 400,
            free_tokens: 8800,
          },
        }}
      />,
    );
    const dialog = screen.getByRole("dialog", { name: "Context breakdown" });
    expect(dialog).toBeInTheDocument();
    expect(dialog.parentElement).toBe(document.body);
    expect(screen.getByText("System prompt")).toBeInTheDocument();
    expect(screen.getByText("Attached files")).toBeInTheDocument();
    expect(screen.getByText("KV cache: Warm")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "View full details" }));
    expect(onClose).toHaveBeenCalled();
    expect(onDetails).toHaveBeenCalled();

    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(2);
  });
});
