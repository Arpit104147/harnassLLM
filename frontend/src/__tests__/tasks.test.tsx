import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { TaskList } from "../features/conversation/TaskList";
import type { ToolItem, TurnPart } from "../state/timeline";
import { taskList, tasksFromNote, withoutTicks } from "../state/tasks";

let count = 0;
const did = (name: string, args: Record<string, unknown>, ok = true): ToolItem => {
  const id = `c${++count}`;
  return {
    call: { id, name, arguments: args },
    result: { tool_call_id: id, tool_name: name, ok, output: "", error: null, diff: "" },
  } as ToolItem;
};
const tools = (...items: ToolItem[]): TurnPart => ({ kind: "tools", items });
const said = (text: string): TurnPart => ({ kind: "text", text });
const states = (given: string[], parts: TurnPart[], live = false) => taskList(given, parts, live).map((i) => i.state);

const GIVEN = ["Fix the login bug", "Write tests for it", "Update the readme"];

describe("task list", () => {
  it("reads the tasks from the note of a message", () => {
    expect(tasksFromNote("[SKILL: x]\n1. Be short.\n\n[TASKS]\n1. Fix the login\n2. Add a test\nAfter each")).toEqual([
      "Fix the login",
      "Add a test",
    ]);
    expect(tasksFromNote("[SKILL: x]\n1. Be short.")).toEqual([]);
  });

  it("ticks a task off when the work goes on to the next one", () => {
    const parts = [tools(did("read", { path: "src/login.py" }))];
    expect(states(GIVEN, parts, true)).toEqual(["active", "open", "open"]);
    parts.push(tools(did("edit", { path: "src/login.py", new: "x" })));
    expect(states(GIVEN, parts, true)).toEqual(["active", "open", "open"]);
    parts.push(tools(did("edit", { path: "tests/test_login.py", new: "def test_x(): ..." })));
    expect(states(GIVEN, parts, true)).toEqual(["done", "active", "open"]);
    parts.push(tools(did("edit", { path: "README.md", new: "# Shop" })));
    expect(states(GIVEN, parts, true)).toEqual(["done", "done", "active"]);
    expect(states(GIVEN, parts)).toEqual(["done", "done", "done"]);
  });

  it("believes what the model says, and hides the sign for it", () => {
    const parts = [tools(did("run", { command: "ls" })), said("Login works.\n\nDone: 1\n\nNow the tests.")];
    expect(states(GIVEN, parts, true)).toEqual(["done", "active", "open"]);
    expect(withoutTicks("Login works.\n\nDone: 1\n\nNow the tests.")).toBe("Login works.\n\nNow the tests.");
    const words = [...parts, said("- Tests for the login: written\n- Readme: could not be updated")];
    expect(states(GIVEN, words)).toEqual(["done", "told", "unseen"]); // the app saw no test
  });

  it("says openly for what nothing was done, and ignores failed steps", () => {
    const parts = [tools(did("edit", { path: "src/login.py" }), did("edit", { path: "README.md" }, false)), said("Finished.")];
    expect(states(GIVEN, parts)).toEqual(["done", "unseen", "unseen"]);
  });

  it("takes the plan of the model for one big task, else shows the way of the work", () => {
    const plan = said("I will do this:\n1. **Draw the field**\n2. Move the snake\n3. Count the score");
    const edit = tools(did("edit", { path: "snake.js", new: "function move() {}" }));
    expect(taskList([], [plan, edit], true).map((i) => i.text)).toEqual(["Draw the field", "Move the snake", "Count the score"]);
    const work = [tools(did("read", { path: "a.py" })), tools(did("edit", { path: "src/a.py" }))];
    expect(taskList([], work, false)).toEqual([
      { text: "Look at the project", state: "done" },
      { text: "Change a.py", state: "done" },
      { text: "Check that it works", state: "unseen" },
    ]);
    expect(states([], [...work, tools(did("run", { command: "pytest" }))])).toEqual(["done", "done", "done"]);
    expect(taskList([], [tools(did("read", { path: "a.py" })), said("It adds numbers.")], false)).toEqual([]);
  });

  it("is open while the model works, and one line when everything is done", () => {
    const items = GIVEN.map((text) => ({ text, state: "done" as const }));
    const { rerender } = render(<TaskList items={[...items.slice(0, 2), { text: GIVEN[2], state: "active" }]} live />);
    expect(screen.getByRole("button", { name: "2 of 3 tasks done" })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("img", { name: "At work" })).toBeInTheDocument();
    rerender(<TaskList items={items} />);
    expect(screen.queryByRole("listitem")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "3 of 3 tasks done" }));
    expect(screen.getAllByRole("listitem")).toHaveLength(3);
  });
});
