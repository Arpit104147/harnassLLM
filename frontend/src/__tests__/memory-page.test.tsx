import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { editable } from "../features/settings/draft";
import { MemoryPage } from "../features/settings/MemoryPage";
import type { Harness } from "../state/useHarness";

const harness = (client: object) => ({ client }) as unknown as Harness;
const entry = (id: number, content: string, over: object = {}) => ({
  id,
  content,
  category: "fact",
  pinned: false,
  scope: "global",
  ...over,
});

async function show(client: object) {
  await act(async () => void render(<MemoryPage draft={editable({} as never)} set={() => {}} h={harness(client)} />));
}

describe("memories about a project's code (0.9.4)", () => {
  it("shows a stale memory with its files, and keeps it or clears the stale ones", async () => {
    const updateMemory = vi.fn(async () => entry(1, "x"));
    const clearStaleMemories = vi.fn(async () => ({ deleted: 1 }));
    const listMemories = vi.fn(async () => [
      entry(1, "Tokens are checked in auth.py", { category: "architecture", files: ["src/auth.py"], stale: true }),
      entry(2, "Keep answers short", { category: "preference" }),
    ]);
    const listStaleMemories = vi.fn(async () => [
      entry(1, "Tokens are checked in auth.py", { scope: "project:/home/me/shop", stale: true }),
      entry(3, "Prices are read in pay.py", { scope: "project:/home/me/shop", stale: true }),
      entry(4, "The parser starts in a.py", { scope: "project:C:\\work\\tool", stale: true }),
    ]);
    await show({ listMemories, listStaleMemories, updateMemory, clearStaleMemories });
    expect(screen.getByText("src/auth.py")).toBeInTheDocument();
    expect(screen.getByText("stale")).toBeInTheDocument();
    expect(screen.getByText(/1 stale/)).toBeInTheDocument();
    await act(async () => void fireEvent.click(screen.getByRole("button", { name: "Still true" })));
    expect(updateMemory).toHaveBeenCalledWith(1, { confirm: true });
    // It asks first, with the number and the projects, also of what the page does not list
    await act(async () => void fireEvent.click(screen.getByRole("button", { name: "Clear stale" })));
    expect(clearStaleMemories).not.toHaveBeenCalled();
    expect(screen.getByText(/Remove 3 memories whose code changed since, of shop \(2\), tool \(1\)\?/)).toBeInTheDocument();
    await act(async () => void fireEvent.click(screen.getByRole("button", { name: "Cancel" })));
    expect(clearStaleMemories).not.toHaveBeenCalled();
    await act(async () => void fireEvent.click(screen.getByRole("button", { name: "Clear stale" })));
    await act(async () => void fireEvent.click(screen.getByRole("button", { name: "Remove 3" })));
    expect(clearStaleMemories).toHaveBeenCalledTimes(1);
  });

  it("says which project a memory belongs to", async () => {
    await show({
      listMemories: async () => [
        entry(1, "We decided to use Postgres", { scope: "project:/home/me/shop" }),
        entry(2, "Colors come from tokens", { scope: "project:C:\\work\\tool", files: ["theme.ts"] }),
        entry(3, "Keep answers short"),
      ],
    });
    expect(screen.getByText("shop")).toHaveAttribute("title", "/home/me/shop");
    expect(screen.getByText("tool")).toHaveAttribute("title", "C:\\work\\tool");
    expect(document.querySelectorAll(".mem-files")).toHaveLength(2);
  });

  it("edits the text of a memory", async () => {
    const updateMemory = vi.fn(async () => entry(2, "Keep answers very short"));
    await show({ listMemories: async () => [entry(2, "Keep answers short")], updateMemory });
    expect(screen.queryByText("stale")).toBeNull();
    expect(screen.queryByRole("button", { name: "Clear stale" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Edit memory" }));
    const field = screen.getByRole("textbox", { name: "Edit memory" });
    fireEvent.change(field, { target: { value: "Keep answers very short" } });
    await act(async () => void fireEvent.keyDown(field, { key: "Enter" }));
    expect(updateMemory).toHaveBeenCalledWith(2, { content: "Keep answers very short" });
    expect(screen.queryByRole("textbox", { name: "Edit memory" })).toBeNull();
  });
});
