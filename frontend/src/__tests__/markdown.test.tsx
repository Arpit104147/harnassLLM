import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Markdown } from "../features/conversation/Markdown";
import { splitMarkdown } from "../features/conversation/splitMarkdown";

describe("splitting an answer into blocks", () => {
  it("splits at blank lines but keeps code and lists in one piece", () => {
    expect(
      splitMarkdown("# Title\n\nText.\n\n1. one\n\n   more\n2. two\n\n```py\na\n\nb\n```\n\nEnd"),
    ).toEqual([
      "# Title\n",
      "Text.\n",
      "1. one\n\n   more\n2. two\n",
      "```py\na\n\nb\n```\n",
      "End",
    ]);
  });

  it("keeps a code block open while it is still being written", () => {
    expect(splitMarkdown("Text\n\n```python\ndef hi():\n\n    pass")).toHaveLength(2);
  });

  it("always finishes and never loses a line, whatever order the lines come in", () => {
    // The old home-made reader ran forever on some of these and froze the whole app
    const parts = [
      "", "  ", "text", "#", "# ", "## T", "#tag", "```", "```c#", "``` py x", "```a```",
      "````md", "~~~", "  ```", "- item", "- ", "- ```sh", "-", "1. one", "`", "> q", "|a|b|",
    ];
    for (const a of parts) {
      for (const b of parts) {
        for (const c of parts) {
          const lines = [a, b, c];
          const kept = splitMarkdown(lines.join("\n")).join("\n").split("\n");
          expect(kept.filter((l) => l.trim())).toEqual(lines.filter((l) => l.trim()));
        }
      }
    }
  });
});

describe("showing an answer", () => {
  it.each([
    ["c# label", "```c#\nint x = 1;\n```", "int x = 1;"],
    ["label with attributes", '```python title="app.py"\nx = 1\n```', "x = 1"],
    ["four backticks around three", "````md\n```js\n1\n```\n````", "```js\n1\n```"],
    ["code inside a list", "1. Run:\n   ```sh\n   ls\n     -a\n   ```", "ls\n  -a"],
  ])("shows a code block with %s and the text after it", (_name, md, code) => {
    const { container } = render(<Markdown text={`${md}\n\nAfter.`} />);
    expect(container.querySelector("pre")?.textContent).toBe(code);
    expect(screen.getByText("After.")).toBeInTheDocument();
  });

  it("shows headings, tables, numbered lists and tasks", () => {
    render(
      <Markdown text={"## Plan\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n3. three\n4. four\n\n- [x] done"} />,
    );
    expect(screen.getByRole("heading", { name: "Plan" })).toBeInTheDocument();
    expect(screen.getAllByRole("cell").map((c) => c.textContent)).toEqual(["1", "2"]);
    expect(screen.getAllByRole("list")[0]).toHaveAttribute("start", "3");
    expect(screen.getByRole("checkbox")).toBeChecked();
  });

  it("never runs or loads anything from the text", () => {
    const { container } = render(
      <Markdown
        text={'<img src=x onerror="alert(1)">\n\n![cat](https://example.com/cat.png)\n\n[bad](javascript:alert(1))'}
      />,
    );
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByRole("link", { name: "cat" })).toHaveAttribute("target", "_blank");
    expect(container.innerHTML).not.toContain("javascript:");
  });
});
