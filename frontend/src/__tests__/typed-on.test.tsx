import { act, fireEvent, render, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { describe, expect, it, vi } from "vitest";
import { DetailsPanel } from "../features/details/DetailsPanel";
import { FoldersPage } from "../features/models/FoldersPage";
import { CloudServices } from "../features/settings/CloudServices";
import { editable } from "../features/settings/draft";
import { MemoryPage } from "../features/settings/MemoryPage";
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
const panel = (h: Harness, tab: "git" | "servers") => <DetailsPanel h={h} tab={tab} onSelectTab={() => {}} onClose={() => {}} />;

describe("what is typed while the last text is being saved", () => {
  const PLACES: [name: string, field: string, button: string | RegExp, first: string, page: (save: () => Promise<never>) => ReactElement][] = [
    ["a new memory", "New memory", /^Add/, "Likes tea", (save) => (
      <MemoryPage draft={editable({} as never)} set={() => {}} h={harness({ listMemories: async () => [], createMemory: save })} />
    )],
    ["a commit message", "Commit message", "Commit", "Repair the total", (save) => panel(harness({ ...git, gitCommit: save }), "git")],
    ["the command of a server", "Dev server command", /^(Start|Run)/, "npm run dev", (save) => (
      panel(harness({ listServers: async () => [], startServer: () => save().then(() => ({ server: { id: "1" }, logs: "" })) }), "servers")
    )],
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
