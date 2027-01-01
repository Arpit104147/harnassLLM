import { act, fireEvent, render, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { describe, expect, it, vi } from "vitest";
import { DetailsPanel } from "../features/details/DetailsPanel";
import { FoldersPage } from "../features/models/FoldersPage";
import { CloudServices } from "../features/settings/CloudServices";
import { editable } from "../features/settings/draft";
import { MemoryPage } from "../features/settings/MemoryPage";
import { PermissionsPage } from "../features/settings/PermissionsPage";
import { SkillsScreen } from "../features/skills/SkillsScreen";
import { SpaceDialog } from "../features/spaces/SpaceDialog";
import type { Harness } from "../state/useHarness";
import { withNewer } from "../utils/typedOn";

/** An answer that only comes when the test wants it. */
function later<T>() {
  let come: (value: T) => void = () => {};
  const promise = new Promise<T>((done) => (come = done));
  return { promise, come: (value: T) => act(async () => come(value)) };
}

const file = (path: string, staged = false) => ({ path, status: "M", staged, unstaged: !staged, untracked: false });
const status = (...files: ReturnType<typeof file>[]) => ({ is_repo: true, root: "/w", branch: "main", upstream: "", ahead: 0, behind: 0, files });
const git = { gitStatus: async () => status(file("a.py", true)), gitBranches: async () => [], gitLog: async () => [] };
const harness = (client: object, over: object = {}) =>
  ({ client, mode: "code", project: "/w", activeSession: { id: "s", workspace_root: "/w" }, refreshInspector: () => {}, ...over }) as unknown as Harness;
const noPorts = async () => ({ ports: [] });
const panel = (h: Harness, tab: "git" | "servers") => <DetailsPanel h={h} tab={tab} onSelectTab={() => {}} onClose={() => {}} />;

describe("what is typed while the last text is being saved", () => {
  const PLACES: [name: string, field: string, button: string | RegExp, first: string, page: (save: () => Promise<never>) => ReactElement][] = [
    ["a new memory", "New memory", /^Add/, "Likes tea", (save) => (
      <MemoryPage draft={editable({} as never)} set={() => {}} h={harness({ listMemories: async () => [], createMemory: save })} />
    )],
    ["a commit message", "Commit message", "Commit", "Repair the total", (save) => panel(harness({ ...git, gitCommit: save }), "git")],
    ["the command of a server", "Dev server command", /^(Start|Run)/, "npm run dev", (save) => (
      panel(harness({ listServers: async () => [], allowedPorts: noPorts, startServer: () => save().then(() => ({ server: { id: "1" }, logs: "" })) }), "servers")
    )],
    ["a port", "Port to allow", "Allow", "30", (save) => panel(harness({ listServers: async () => [], allowedPorts: noPorts, allowPort: save }), "servers")],
    ["a folder with models", "Folder with models", "Add folder", "/home/me/models", (save) => (
      <FoldersPage folders={[]} downloadFolder="/d" ownFolder count={0} onChangeDownloads={save} onChange={save} onRefresh={save} />
    )],
    ["a key", "Paste a key of any service", "Connect Groq", "gsk_abcdefgh1234", (save) => {
      const groq = { id: "groq", name: "Groq", note: "", starts: ["gsk_"], connected: false, models: 0, key_preview: "" };
      const client = { cloudServices: async () => [groq], connectCloud: () => save().then(() => ({ ...groq, connected: true, models: 2 })) };
      return <CloudServices client={client as never} onChanged={() => {}} />;
    }],
  ];

  it.each(PLACES)("stays in the field for %s, and only the saved text goes", async (_name, label, button, first, page) => {
    const saved = [later<never>(), later<never>()];
    let calls = 0;
    await act(async () => void render(page(() => saved[calls++].promise)));
    const field = () => screen.getByRole<HTMLInputElement>("textbox", { name: label });
    const input = screen.queryByRole("textbox", { name: label }) ? field() : (screen.getByLabelText(label) as HTMLInputElement);
    const go = () => fireEvent.click(screen.getByRole("button", { name: button }));

    fireEvent.change(input, { target: { value: first } });
    go();
    fireEvent.change(input, { target: { value: `${first}99` } });
    await saved[0].come(undefined as never);
    expect(input).toHaveValue(`${first}99`);

    go();
    await saved[1].come(undefined as never);
    expect(calls).toBe(2);
    expect(input).toHaveValue("");
  });

  it("is kept with everything else that was changed, and the rest is as it was saved", () => {
    const sent = { name: "Sam ", tea: true, sugar: 1 };
    expect(withNewer({ name: "Sam", tea: true, sugar: 1 }, sent, { ...sent, sugar: 2 })).toEqual({ name: "Sam", tea: true, sugar: 2 });
  });
});

describe("a slow answer in the Git tab", () => {
  const diff = (line: string) => ({ diff: `@@ -1,0 +1,1 @@\n+${line}` });

  it("never shows the changes of one file under the name of another", async () => {
    const answers = { "big.py": later<{ diff: string }>(), "small.py": later<{ diff: string }>() };
    const client = {
      ...git,
      gitStatus: async () => status(file("big.py"), file("small.py")),
      gitDiff: (_: string, path: keyof typeof answers) => answers[path].promise,
    };
    await act(async () => void render(panel(harness(client), "git")));
    fireEvent.click(screen.getByRole("button", { name: "big.py" }));
    fireEvent.click(screen.getByRole("button", { name: "small.py" }));
    await answers["small.py"].come(diff("a small change"));
    await answers["big.py"].come(diff("a big change"));
    expect(screen.getByRole("region", { name: "Diff for small.py" })).toHaveTextContent("a small change");
    expect(screen.queryByText("a big change")).toBeNull();
  });

  it("never lists the files of the project before", async () => {
    const answers = { "/big": later<ReturnType<typeof status>>(), "/small": later<ReturnType<typeof status>>() };
    const client = { ...git, gitStatus: vi.fn((ws: keyof typeof answers) => answers[ws].promise) };
    const at = (project: string) => panel(harness(client, { project, activeSession: null }), "git");
    const { rerender } = render(at("/big"));
    rerender(at("/small"));
    await answers["/small"].come(status(file("small.py")));
    await answers["/big"].come(status(file("big.py")));
    expect(screen.getByRole("button", { name: "Discard small.py" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Discard big.py" })).toBeNull();
  });
});

describe("an answer that comes late", () => {
  const entry = (id: number, content: string) => ({ id, content, category: "fact", pinned: false });

  it("does not bring the memories of an earlier filter", async () => {
    const answers = new Map<string, ReturnType<typeof later<object[]>>>();
    const listMemories = (query: string) => {
      answers.set(query, later<object[]>());
      return answers.get(query)!.promise;
    };
    await act(async () => void render(<MemoryPage draft={editable({} as never)} set={() => {}} h={harness({ listMemories })} />));
    const filter = screen.getByRole("searchbox", { name: "Filter memories" });
    fireEvent.change(filter, { target: { value: "p" } });
    fireEvent.change(filter, { target: { value: "python" } });
    await answers.get("python")!.come([entry(1, "Uses python")]);
    await answers.get("p")!.come([entry(2, "Likes pizza")]);
    expect(screen.getByText("Uses python")).toBeInTheDocument();
    expect(screen.queryByText("Likes pizza")).toBeNull();
  });

  const skills = (saveSkill: () => Promise<unknown>) =>
    harness({ saveSkill, constitution: async () => ({ text: "", tokens: 0 }) }, { skills: [], live: null, refreshSkills: async () => {}, setBanner: () => {} });
  const field = (name: string) => screen.getByRole("textbox", { name });
  const write = (name: string, text: string) => fireEvent.change(field(name), { target: { value: text } });

  it("does not close the form of the next skill", async () => {
    const saved = later<{ name: string }>();
    await act(async () => void render(<SkillsScreen h={skills(() => saved.promise)} />));
    fireEvent.click(screen.getByRole("button", { name: "New skill" }));
    write("Name", "first-one");
    write("What to tell the model", "Do it.");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    fireEvent.click(screen.getByRole("button", { name: "New skill" }));
    write("What to tell the model", "The second text, written by hand.");
    await saved.come({ name: "first-one" });
    expect(field("What to tell the model")).toHaveValue("The second text, written by hand.");
  });

  it("does not take away what was typed into the same form, which can be saved again", async () => {
    const saved = [later<{ name: string }>(), later<{ name: string }>()];
    const saveSkill = vi.fn(() => saved[saveSkill.mock.calls.length - 1].promise);
    const h = skills(saveSkill);
    const { rerender } = render(<SkillsScreen h={h} />);
    fireEvent.click(screen.getByRole("button", { name: "New skill" }));
    write("Name", "first-one");
    write("What to tell the model", "Do it.");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    write("What to tell the model", "Do it well.");
    await saved[0].come({ name: "first-one" });
    rerender(<SkillsScreen h={{ ...h, skills: [{ name: "first-one", source: "global", mode: "chat", enabled: true, tokens: 5 }] } as never} />);
    expect(field("What to tell the model")).toHaveValue("Do it well.");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await saved[1].come({ name: "first-one" });
    expect(saveSkill).toHaveBeenCalledTimes(2);
  });
});

describe("a new space with a file that cannot be read", () => {
  it("is made once, and keeps the files that were added", async () => {
    const space = { id: "p1", name: "Thesis", description: "", instructions: "" };
    const client = {
      createSpace: vi.fn(async () => space),
      updateSpace: vi.fn(async () => space),
      uploadSpaceDocument: vi.fn(async (_: string, file: File) => {
        if (file.name === "scan.pdf") throw new Error("This PDF has no text.");
      }),
    };
    const onChanged = vi.fn();
    const onClose = vi.fn();
    const { container } = render(<SpaceDialog h={harness(client)} space={null} onClose={onClose} onChanged={onChanged} />);
    fireEvent.change(screen.getByRole("textbox", { name: "Name" }), { target: { value: "Thesis" } });
    const files = [new File(["a"], "notes.txt"), new File(["b"], "scan.pdf")];
    fireEvent.change(container.querySelector("input[type=file]")!, { target: { files } });
    fireEvent.click(screen.getByRole("button", { name: "Create space" }));
    expect(await screen.findByText("This PDF has no text.")).toBeInTheDocument();
    expect(onChanged).toHaveBeenCalledWith(space); // the list shows it already
    expect(screen.queryByText("notes.txt")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Remove scan.pdf/ }));
    fireEvent.click(screen.getByRole("button", { name: "Create space" }));
    await vi.waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(client.createSpace).toHaveBeenCalledTimes(1);
    expect(client.updateSpace).toHaveBeenCalledWith("p1", expect.objectContaining({ name: "Thesis" }));
  });
});

describe("a button whose work fails", () => {
  it("says so for a server and for a permission", async () => {
    const servers = [{ id: "1", command: "npm run dev", running: true, port: null, url: "" }];
    const stopServer = async () => {
      throw new Error("The server does not answer.");
    };
    await act(async () => void render(panel(harness({ listServers: async () => servers, allowedPorts: noPorts, stopServer }), "servers")));
    await act(async () => void fireEvent.click(screen.getByRole("button", { name: "Stop server" })));
    expect(screen.getByText("The server does not answer.")).toBeInTheDocument();

    const h = { rules: [{ id: 3, action: "cmd_exec", pattern: "npm test", workspace_root: "/w" }], revokeRule: async () => stopServer() };
    render(<PermissionsPage draft={editable({ terminal_mode: "advanced" } as never)} set={() => {}} h={h as never} />);
    await act(async () => void fireEvent.click(screen.getByRole("button", { name: "Stop allowing npm test" })));
    expect(screen.getByRole("alert")).toHaveTextContent("The server does not answer.");
  });
});
