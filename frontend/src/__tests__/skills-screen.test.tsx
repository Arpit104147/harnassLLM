import { skillTitle } from "../features/skills/SkillName";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { HarnassClient, SkillDocument } from "../api/client";
import { SkillsScreen } from "../features/skills/SkillsScreen";
import { readDraft } from "../features/skills/skillDraft";
import type { Harness } from "../state/useHarness";
import { aSkill } from "./samples";

const SKILLS = [
  aSkill("fix-tests", { triggers: [], examples: ["make the tests green"] }),
  aSkill("plan-task", { group: "Plan" }),
  aSkill("our-routes", { source: "workspace", group: "Your own", path: "/w/shop/.harness/skills/our-routes/SKILL.md" }),
  aSkill("pdf-forms", { source: "workspace", group: "Your own", read_only: true }),
];

function setup(over: Partial<Harness> = {}, answers: Record<string, unknown> = {}) {
  const client = {
    trySkills: vi.fn(async () => ({
      chosen: [{ name: "fix-tests", reasons: ["tests"], tokens: 60 }],
      others: [{ name: "plan-task", reasons: ["first"], tokens: 60 }],
    })),
    constitution: vi.fn(async () => ({ text: "Always:\n1. Be honest.\n2. Ask before you delete.", tokens: 101 })),
    saveSkill: vi.fn(async (name: string) => aSkill(name, { source: "workspace" })),
    deleteSkill: vi.fn(async () => ({ deleted: true })),
    switchSkill: vi.fn(async () => ({ enabled: false })),
    importSkill: vi.fn(async () => {
      throw new Error("Choose a folder with a SKILL.md, or a Markdown file.");
    }),
    ...answers,
  };
  const h = {
    client: client as unknown as HarnassClient,
    skills: SKILLS as SkillDocument[],
    project: "/w/shop",
    mode: "code",
    web: false,
    activeSession: { id: "s1", title: "Fix login" },
    live: null,
    refreshSkills: vi.fn(async () => {}),
    setBanner: vi.fn(),
    ...over,
  } as unknown as Harness;
  render(<SkillsScreen h={h} />);
  return { client, h };
}

const type = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe("skills screen", () => {
  it("lists the user's own skills first, and switches single ones off", async () => {
    const { client, h } = setup();
    const titles = screen.getAllByRole("heading", { level: 2 }).map((e) => e.textContent);
    expect(titles).toEqual(["Your own", "Plan", "Fix"]);
    expect(within(screen.getByRole("region", { name: "Your own" })).getAllByText("shop")).toHaveLength(2);
    fireEvent.click(screen.getByRole("switch", { name: "Use Fix tests" }));
    expect(client.switchSkill).toHaveBeenCalledWith("fix-tests", false);
    await waitFor(() => expect(h.refreshSkills).toHaveBeenCalled());
  });

  it("shows the rules that are always on", async () => {
    setup();
    const card = (await screen.findByText("Always on: the constitution")).closest("details")!;
    expect(card).toHaveTextContent("101 tokens");
    expect(card).toHaveTextContent("2 rules for every model, in every mode");
    expect(within(card).getAllByRole("listitem", { hidden: true }).map((e) => e.textContent)).toEqual([
      "Be honest.",
      "Ask before you delete.",
    ]);
  });

  it("shows which skill a message would get", async () => {
    const { client } = setup();
    type("Message to try", "make the tests green");
    const chosen = await screen.findByTitle("Would be used: tests");
    expect(client.trySkills).toHaveBeenCalledWith(
      "make the tests green",
      { chatOnly: false, web: false, workspaceRoot: "/w/shop" },
      expect.anything(),
    );
    fireEvent.click(chosen);
    const panel = screen.getByRole("complementary", { name: "Fix tests" });
    expect(panel).toHaveTextContent("1. Do it.");
    expect(within(panel).getByRole("listitem")).toHaveTextContent("make the tests green");
    expect(within(panel).queryByText("Words that call it")).toBeNull();
  });

  it("writes a new skill, and says what is wrong with its name", async () => {
    const { client } = setup();
    fireEvent.click(screen.getByRole("button", { name: "New skill" }));
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    type("Name", "Plan task");
    type("What to tell the model", "1. Ask first.");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("already");
    type("Name", "ledger");
    type("Words that call it", "ledger!, book keeping,, ");
    // Chats belong to no project, so only a skill for all projects can work there
    expect(screen.queryByLabelText("Works in")).toBeNull();
    type("Use it for", "global");
    type("Works in", "any");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(client.saveSkill).toHaveBeenCalledWith(
        "ledger",
        {
          description: "",
          triggers: ["ledger!", "book keeping"],
          procedure: "1. Ask first.",
          mode: "any",
          scope: "global",
        },
        "/w/shop",
      ),
    );
  });

  it("saves skills for Chat where Chat finds them", async () => {
    const translate = aSkill("translate", { mode: "chat", group: "Chat", examples: ["say it in french"] });
    const { client } = setup({ mode: "chat", skills: [translate] });
    fireEvent.click(screen.getByRole("button", { name: /^Translate/ }));
    fireEvent.click(screen.getByRole("button", { name: "Make my own version" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    const place = expect.objectContaining({ mode: "chat", scope: "global" });
    await waitFor(() => expect(client.saveSkill).toHaveBeenCalledWith("translate", place, "/w/shop"));
    fireEvent.click(screen.getByRole("button", { name: "New skill" }));
    expect(screen.getByLabelText("Use it for")).toHaveValue("global");
    expect(screen.getByLabelText("Works in")).toHaveValue("chat");
    type("Use it for", "workspace"); // then it is for Code
    expect(screen.queryByLabelText("Works in")).toBeNull();
    type("What to tell the model", "A rule. ".repeat(200));
    expect(screen.getByText(/^This is long/)).toBeInTheDocument();
  });

  it("changes own skills, and only makes copies of the others", async () => {
    const { client } = setup();
    for (const name of ["fix-tests", "pdf-forms"]) {
      fireEvent.click(screen.getByRole("button", { name: new RegExp(`/${name}`) }));
      expect(screen.getByRole("button", { name: "Make my own version" })).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /^Delete / })).toBeNull();
    }
    fireEvent.click(screen.getByRole("button", { name: /^Our routes/ }));
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    expect(screen.queryByLabelText("Name")).toBeNull();
    expect(screen.getByLabelText("Words that call it")).toHaveValue("one!, two words");
    fireEvent.click(screen.getByRole("button", { name: "Close" }));

    fireEvent.click(screen.getByRole("button", { name: /^Our routes/ }));
    fireEvent.click(screen.getByRole("button", { name: "Delete Our routes" }));
    expect(client.deleteSkill).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Confirm delete Our routes" }));
    await waitFor(() => expect(client.deleteSkill).toHaveBeenCalledWith("our-routes", "/w/shop"));
  });

  it("lets the model write a skill while the user watches", async () => {
    let write = (_text: string) => {};
    let finish = () => {};
    const draftSkill = vi.fn((_id: string, onText: (text: string) => void) => {
      write = onText;
      return new Promise<string>((done) => {
        finish = () => done("");
      });
    });
    setup({}, { draftSkill });
    fireEvent.click(screen.getByRole("button", { name: "Make from this session" }));
    act(() => write("---\nname: Run Checks\ndescription: Before every"));
    expect(screen.getByLabelText("Name")).toHaveValue("run-checks");
    expect(screen.getByLabelText("What it is for")).toHaveValue("Before every");
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    act(() => write("---\nname: Run Checks\ndescription: Before every commit\ntriggers: check\n---\n1. Run make"));
    await act(async () => finish());
    expect(screen.getByLabelText("What to tell the model")).toHaveValue("1. Run make");
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });

  it("explains why an import does not work", async () => {
    setup({ activeSession: null });
    expect(screen.getByRole("button", { name: "Make from this session" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Import" }));
    const dialog = screen.getByRole("dialog", { name: "Import a skill" });
    fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: "/nope" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Import" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Choose a folder");
  });
});

describe("a skill written by a model", () => {
  it("is read even when it is wrapped in a code block or has no head", () => {
    const text = '```markdown\n---\nname: "x-y"\ntriggers: [a, b c]\n---\n\n1. One\n2. Two\n```';
    expect(readDraft(text)).toEqual({ name: "x-y", description: "", triggers: "a, b c", procedure: "1. One\n2. Two" });
    expect(readDraft("Just do it.")).toMatchObject({ name: "", procedure: "Just do it." });
    expect(readDraft("---\nname: half")).toMatchObject({ name: "half", procedure: "" });
  });
});

describe("skill titles", () => {
  it("uses the title of a skill, or its name as words", () => {
    const skills = [aSkill("debug-verify", { title: "Fix an error" })];
    expect(skillTitle("debug-verify", skills)).toBe("Fix an error");
    expect(skillTitle("my_release-notes", skills)).toBe("My release notes");
  });
});
