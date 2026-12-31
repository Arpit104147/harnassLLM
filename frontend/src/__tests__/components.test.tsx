import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { LoadedModelInfo, PermissionPrompt, SessionInfo } from "../api/client";
import { Composer, justText } from "../features/composer/Composer";
import { ModelMenu, shortlist } from "../features/composer/ModelMenu";
import { fitInside } from "../features/composer/prepareFile";
import { AnswerStats } from "../features/conversation/AnswerStats";
import { Conversation } from "../features/conversation/Conversation";
import { PermissionCard } from "../features/conversation/PermissionCard";
import { TurnStatus } from "../features/conversation/TurnStatus";
import type { RuntimeSettingsResponse } from "../api/client";
import { userNames } from "../utils/profile";
import { greeting, Ideas, Welcome } from "../features/conversation/Welcome";
import { SettingsDialog } from "../features/settings/SettingsDialog";
import type { AppUpdates } from "../features/updates/useAppUpdate";
import { Sidebar } from "../features/sidebar/Sidebar";
import { type LiveTurn, applyTurnEvent } from "../state/liveTurn";
import { showAll } from "../utils/describe";
import type { TimelineEntry } from "../state/timeline";
import type { Harness } from "../state/useHarness";
import { aSkill } from "./samples";

const model = (id: string, is_loaded = false) => ({ model_id: id, is_loaded }) as LoadedModelInfo;

describe("model menu", () => {
  const models = ["a/one", "a/two", "a/three", "a/four", "a/five"].map((id) => model(id));
  const setup = (over: Partial<Parameters<typeof ModelMenu>[0]> = {}) => {
    const props = {
      models: [...models, model("a/ready", true)],
      activeId: "a/five",
      offline: false,
      effort: { levels: ["low", "high", "max"], current: "high", standard: "low" },
      keepThinking: false,
      onSelectModel: vi.fn(),
      onSelectEffort: vi.fn(),
      onToggleKeepThinking: vi.fn(),
      onManageModels: vi.fn(),
      onLoadSettings: vi.fn(),
      ...over,
    };
    render(<ModelMenu {...props} />);
    return props;
  };
  const open = () => fireEvent.click(screen.getByRole("button", { name: /^Model:/ }));

  it("lists loaded models first and always the current one", () => {
    expect(shortlist([...models, model("a/ready", true)], "a/five").map((m) => m.model_id)).toEqual([
      "a/ready", "a/one", "a/two", "a/five",
    ]);
  });

  it("works with the keyboard alone", () => {
    const props = setup();
    open();
    expect(screen.getByRole("menuitemradio", { name: "Five" })).toHaveFocus();
    fireEvent.keyDown(document.activeElement!, { key: "ArrowDown" });
    expect(screen.getByRole("menuitem", { name: /Effort/ })).toHaveFocus();
    fireEvent.keyDown(document.activeElement!, { key: "ArrowRight" });
    expect(screen.getByRole("menuitemradio", { name: "High" })).toHaveFocus();
    fireEvent.keyDown(document.activeElement!, { key: "ArrowDown" });
    fireEvent.click(document.activeElement!);
    expect(props.onSelectEffort).toHaveBeenCalledWith("max");
    open();
    fireEvent.keyDown(document.activeElement!, { key: "2" });
    expect(props.onSelectModel).toHaveBeenCalledWith("a/one");
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("offers Auto and marks the suggested effort without picking it", async () => {
    const props = setup({
      effort: { levels: ["low", "high", "max"], current: "max", standard: "low" },
      onSuggest: async () => ({ level: "high", note: "Suggested, because it is a large change." }),
    });
    open();
    fireEvent.click(screen.getByRole("menuitem", { name: /Effort/ }));
    expect(await screen.findByText("Suggested")).toHaveAttribute("title", "Suggested, because it is a large change.");
    expect(screen.getByRole("menuitemradio", { name: /^High/ })).toHaveTextContent("Suggested");
    expect(props.onSelectEffort).not.toHaveBeenCalled();
    expect(screen.getByRole("menuitemradio", { name: "Max" })).toHaveAttribute("aria-checked", "true");
    fireEvent.click(screen.getByRole("menuitemradio", { name: /^Auto/ }));
    expect(props.onSelectEffort).toHaveBeenCalledWith("auto");
  });

  it("asks once when it opens, about the text of that moment, and drops an answer for an older text", async () => {
    const answers: ((found: { level: string; note: string } | null) => void)[] = [];
    const signals: AbortSignal[] = [];
    const onSuggest = vi.fn((signal: AbortSignal) => {
      signals.push(signal);
      return new Promise<{ level: string; note: string } | null>((done) => answers.push(done));
    });
    setup({ onSuggest });
    expect(onSuggest).not.toHaveBeenCalled();
    open();
    fireEvent.click(screen.getByRole("menuitem", { name: /Effort/ }));
    expect(onSuggest).toHaveBeenCalledTimes(1);
    open(); // closed again
    expect(signals[0].aborted).toBe(true);
    open();
    fireEvent.click(screen.getByRole("menuitem", { name: /Effort/ }));
    await act(async () => answers[0]({ level: "max", note: "" })); // about the text before
    expect(screen.queryByText("Suggested")).toBeNull();
    await act(async () => answers[1](null)); // an empty message box
    expect(screen.queryByText("Suggested")).toBeNull();
  });

  it("does not ask while the app picks the effort itself", () => {
    const onSuggest = vi.fn(async () => null);
    setup({ onSuggest, effort: { levels: ["low", "high"], current: "auto", standard: "low" } });
    open();
    expect(onSuggest).not.toHaveBeenCalled();
  });

  it("shows what Auto used next to the model", () => {
    setup({ effort: { levels: ["low", "high", "max"], current: "auto", standard: "low", used: "high" } });
    expect(screen.getByRole("button", { name: /^Model:/ })).toHaveTextContent("Auto (High)");
  });

  it("opens the load settings from the gear, or for every choice if wanted", () => {
    window.localStorage.clear();
    const own = ["a/one", "a/two"].map((id) => ({ ...model(id), provider: "llamacpp" }) as LoadedModelInfo);
    const loaded = { ...model("a/ready", true), provider: "llamacpp" } as LoadedModelInfo;
    const props = setup({ models: [...own, loaded], activeId: "a/one", effort: null });
    open();
    fireEvent.keyDown(document.activeElement!, { key: "ArrowRight" });
    expect(screen.getByRole("menuitem", { name: "Load settings of One" })).toHaveFocus();
    fireEvent.keyDown(document.activeElement!, { key: "ArrowDown" });
    expect(screen.getByRole("menuitemradio", { name: /Two/ })).toHaveFocus();
    fireEvent.click(screen.getByRole("menuitem", { name: "Load settings of Two" }));
    expect(props.onLoadSettings).toHaveBeenCalledWith("a/two");
    expect(props.onSelectModel).not.toHaveBeenCalled();

    open();
    fireEvent.click(screen.getByRole("menuitemcheckbox", { name: "Choose load settings by hand" }));
    fireEvent.keyDown(screen.getByRole("menuitemradio", { name: /Two/ }), { key: "3" });
    expect(props.onLoadSettings).toHaveBeenLastCalledWith("a/two");
    open(); // a loaded model is simply chosen
    fireEvent.click(screen.getByRole("menuitemradio", { name: /Ready/ }));
    expect(props.onSelectModel).toHaveBeenCalledWith("a/ready");
    window.localStorage.clear();
  });

  it("offers only what the model can do", () => {
    setup({ effort: null, keepThinking: null });
    open();
    expect(screen.queryByRole("menuitem", { name: /Effort|Thinking/ })).toBeNull();
    fireEvent.click(screen.getByRole("menuitem", { name: "More models" }));
    expect(screen.getByRole("menuitemradio", { name: "Three" })).toBeInTheDocument();
  });

  it("says Thinking for models that only know on and off", () => {
    setup({ effort: { levels: ["off", "on"], current: "on", standard: "off" } });
    expect(screen.getByRole("button", { name: /^Model:/ })).toHaveTextContent("FiveThinking");
    open();
    expect(screen.getByRole("menuitem", { name: /Thinking/ })).toBeInTheDocument();
  });
});

describe("message box", () => {
  const setup = (over: Partial<Parameters<typeof Composer>[0]> = {}) => {
    const props = {
      mode: "code" as const,
      busy: false,
      placeholder: "Message",
      modelMenu: null,
      webEnabled: false,
      terminalMode: "advanced" as const,
      canSeeImages: null,
      draft: null,
      unsent: { current: justText("") },
      skills: [aSkill("safe-edit"), aSkill("fix-tests"), aSkill("translate", { mode: "chat" })],
      onFindSkill: vi.fn(async (text: string) => [
        ...(text.includes("refactor") ? [{ name: "safe-edit", reasons: ["refactor"], tokens: 80 }] : []),
        ...(text.includes("tests") ? [{ name: "fix-tests", reasons: ["tests"], tokens: 71 }] : []),
      ]),
      onFindFiles: vi.fn(async () => ["src/app.py"]),
      jobProblem: null,
      onToggleWeb: vi.fn(),
      onChangeTerminalMode: vi.fn(),
      onSend: vi.fn(),
      onStop: vi.fn(),
      onSlash: vi.fn(),
      ...over,
    };
    render(<Composer {...props} />);
    const box = screen.getByRole("textbox", { name: "Message" });
    const type = (value: string) => fireEvent.change(box, { target: { value } });
    return { props, box, type, enter: () => fireEvent.keyDown(box, { key: "Enter" }) };
  };

  it("offers four permissions and says what each one means", () => {
    const { props } = setup({ terminalMode: "bypass" });
    const button = screen.getByRole("button", { name: "Permissions: Full access" });
    fireEvent.click(button);
    const choices = screen.getAllByRole("menuitemradio");
    expect(choices.map((c) => c.firstChild?.firstChild?.textContent)).toEqual([
      "Ask before edits",
      "Accept edits",
      "Full access",
      "Only read and test",
    ]);
    expect(choices[2]).toHaveFocus();
    fireEvent.keyDown(choices[2], { key: "ArrowDown" });
    expect(choices[3]).toHaveFocus();
    expect(screen.getByText(/always blocked/)).toBeInTheDocument();
    fireEvent.click(choices[1]);
    expect(props.onChangeTerminalMode).toHaveBeenCalledWith("accept_edits");
    expect(screen.queryByRole("menu")).toBeNull();

    fireEvent.click(button);
    fireEvent.keyDown(screen.getAllByRole("menuitemradio")[2], { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
    expect(button).toHaveFocus();
  });

  it("sends with Enter, and not while an answer is running", () => {
    const { props, box, type, enter } = setup();
    enter();
    expect(props.onSend).not.toHaveBeenCalled();
    type("  hello ");
    enter();
    expect(props.onSend).toHaveBeenCalledWith("hello", { files: [] });
    expect(box).toHaveValue("");
  });

  it("shows Stop while busy", () => {
    const { props, type, enter } = setup({ busy: true });
    type("next");
    enter();
    expect(props.onSend).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    expect(props.onStop).toHaveBeenCalled();
  });

  it("runs commands, and sends paths and unknown commands as text", () => {
    const { props, box, type, enter } = setup();
    type("/com");
    fireEvent.keyDown(box, { key: "Tab" });
    expect(props.onSlash).toHaveBeenLastCalledWith("/compress", "");
    type("/checkpoint login done");
    enter();
    expect(props.onSlash).toHaveBeenLastCalledWith("/checkpoint", "login done");
    type("/plan add dark mode");
    enter();
    expect(props.onSend).toHaveBeenLastCalledWith("add dark mode", { files: [], planMode: true });
    for (const text of ["/safe-edit rename x", "/skill safe-edit rename x"]) {
      type(text);
      enter();
      expect(props.onSend).toHaveBeenLastCalledWith("rename x", { files: [], skill: "safe-edit" });
    }
    type("/home/me/file.txt is broken");
    enter();
    expect(props.onSend).toHaveBeenLastCalledWith("/home/me/file.txt is broken", { files: [] });
  });

  it("offers only commands that make sense in Chat", () => {
    const { type } = setup({ mode: "chat" });
    type("/");
    const menu = screen.getByRole("listbox", { name: "Commands" });
    expect(within(menu).getByText("/web")).toBeInTheDocument();
    expect(within(menu).queryByText("/graph")).toBeNull();
    expect(screen.queryByRole("combobox", { name: "Permissions" })).toBeNull();
  });

  it("shows the skill that fits, and sends the message without it when it is removed", async () => {
    const { props, type, enter } = setup();
    type("fix the tests");
    const remove = await screen.findByRole("button", { name: "Send without the skill Fix tests" });
    enter();
    // The server chooses it the same way, so nothing has to be said
    expect(props.onSend).toHaveBeenLastCalledWith("fix the tests", { files: [] });
    expect(remove).not.toBeInTheDocument();
    type("fix the tests again");
    fireEvent.click(await screen.findByRole("button", { name: /without the skill/ }));
    expect(screen.queryByText("/fix-tests")).toBeNull();
    enter();
    expect(props.onSend).toHaveBeenLastCalledWith("fix the tests again", { files: [], skill: "none" });
    type("more tests"); // the next message starts fresh
    expect(await screen.findByText("/fix-tests")).toBeInTheDocument();
  });

  it("shows several skills in one place, says why, and leaves out what the user removes", async () => {
    const { props, type, enter } = setup();
    type("refactor it and fix the tests");
    const chip = await screen.findByRole("button", { name: "2 skills" });
    fireEvent.click(chip);
    const menu = screen.getByRole("dialog", { name: "Skills for this message" });
    expect(menu).toHaveTextContent("Because of: refactor");
    expect(menu).toHaveTextContent("Together 151 tokens");
    fireEvent.click(within(menu).getByRole("button", { name: "Leave out Fix tests" }));
    expect(screen.getByText("/safe-edit")).toBeInTheDocument(); // one left, so it stands there by name
    enter();
    expect(props.onSend).toHaveBeenLastCalledWith("refactor it and fix the tests", { files: [], skill: "safe-edit" });
  });

  it("lets you choose several skills by hand", () => {
    const { props, type, enter } = setup();
    for (const name of ["safe-edit", "fix-tests", "safe-edit"]) {
      type(`/${name}`);
      fireEvent.click(screen.getByRole("option", { name: new RegExp(`/${name}`) }));
    }
    expect(screen.getByRole("button", { name: "2 skills" })).toBeInTheDocument();
    type("go on");
    enter();
    expect(props.onSend).toHaveBeenLastCalledWith("go on", { files: [], skill: "safe-edit,fix-tests" });
  });

  it("lets you choose a skill with a slash", async () => {
    const { props, box, type, enter } = setup();
    type("/edit");
    fireEvent.click(screen.getByRole("option", { name: /^Safe edit/ }));
    expect(box).toHaveValue("");
    expect(screen.getByText("/safe-edit")).toBeInTheDocument();
    type("the tests too"); // another one would fit, but the choice stays
    await waitFor(() => expect(props.onFindSkill).toHaveBeenCalled());
    enter();
    expect(props.onSend).toHaveBeenLastCalledWith("the tests too", { files: [], skill: "safe-edit" });
    type("/translate"); // only in Chat
    expect(screen.queryByRole("listbox")).toBeNull();
    vi.mocked(props.onSend).mockClear();
    type("/fix-t");
    enter(); // the start of a name chooses it, and is not sent as a message
    expect(props.onSend).not.toHaveBeenCalled();
    expect(screen.getByText("/fix-tests")).toBeInTheDocument();
  });

  it("puts a project file into the message", async () => {
    const { box, type } = setup();
    type("look at @app");
    fireEvent.click(await screen.findByRole("option", { name: "@src/app.py" }));
    expect(box).toHaveValue("look at @src/app.py ");
  });

  it("attaches files, and warns when the model cannot see pictures", async () => {
    const { props, enter } = setup({ canSeeImages: false });
    const picture = new File(["x"], "cat.png", { type: "image/png" });
    const notes = new File(["y"], "notes.txt", { type: "text/plain" });
    fireEvent.change(screen.getByLabelText("Add files"), { target: { files: [picture, notes] } });
    expect(await screen.findByText(/cannot see pictures/)).toBeInTheDocument();
    expect(await screen.findByRole("img", { name: "cat.png" })).toBeInTheDocument(); // the picture itself, not only its name
    await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Remove cat.png" }));
    expect(screen.queryByText(/cannot see pictures/)).toBeNull();
    enter();
    expect(props.onSend).toHaveBeenCalledWith("", { files: [notes] });
  });

  it("sends a whole job when Long job is on, and is off again afterwards", () => {
    const { props, box, type, enter } = setup();
    const chip = screen.getByRole("button", { name: "Long job" });
    fireEvent.click(chip);
    expect(chip).toHaveAttribute("aria-pressed", "true");
    expect(box).toHaveFocus();
    expect(box).toHaveAttribute("placeholder", "Describe the whole job. The app splits it into tasks.");
    type("Build a shop");
    enter();
    expect(props.onSend).toHaveBeenLastCalledWith("Build a shop", { job: true });
    expect(chip).toHaveAttribute("aria-pressed", "false");
    type("thanks");
    enter();
    expect(props.onSend).toHaveBeenLastCalledWith("thanks", { files: [] });
  });

  it("begins a long job with /job, alone or with the text behind it", () => {
    const { props, box, type, enter } = setup();
    const chip = screen.getByRole("button", { name: "Long job" });
    type("/jo");
    enter();
    expect(props.onSlash).not.toHaveBeenCalled();
    expect(box).toHaveValue("");
    expect(chip).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(chip);
    type("/job");
    enter();
    expect(chip).toHaveAttribute("aria-pressed", "true");
    // Other commands go on as always
    type("/plan the search");
    enter();
    expect(props.onSend).toHaveBeenLastCalledWith("the search", { files: [], planMode: true });
    type("/job Build a shop\nwith a cart");
    expect(chip).toHaveAttribute("aria-pressed", "true");
    enter();
    expect(props.onSend).toHaveBeenLastCalledWith("Build a shop\nwith a cart", { job: true });
    expect(chip).toHaveAttribute("aria-pressed", "false");
  });

  it("has no long job in Chat, with files, or while another one is not done", async () => {
    setup({ mode: "chat" });
    expect(screen.queryByRole("button", { name: "Long job" })).toBeNull();
    cleanup();
    const { props, type, enter } = setup({ jobProblem: "The job of this session is not done." });
    type("Build a shop");
    expect(screen.queryByText("The job of this session is not done.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Long job" }));
    expect(screen.getByText("The job of this session is not done.")).toBeInTheDocument();
    enter();
    expect(props.onSend).not.toHaveBeenCalled();
    cleanup();
    setup();
    const notes = new File(["y"], "notes.txt", { type: "text/plain" });
    fireEvent.change(screen.getByLabelText("Add files"), { target: { files: [notes] } });
    type("Build a shop");
    fireEvent.click(screen.getByRole("button", { name: "Long job" }));
    expect(await screen.findByText(/^A long job begins with text only/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  });

  it("keeps the switch together with the text while another page is open", () => {
    const { props } = setup();
    fireEvent.click(screen.getByRole("button", { name: "Long job" }));
    cleanup();
    render(<Composer {...props} />);
    expect(screen.getByRole("button", { name: "Long job" })).toHaveAttribute("aria-pressed", "true");
  });

  it("keeps the files and chosen skills as well, but no skill of another mode", async () => {
    const { props, type } = setup();
    fireEvent.change(screen.getByLabelText("Add files"), { target: { files: [new File(["y"], "notes.txt")] } });
    expect(await screen.findByText("notes.txt")).toBeInTheDocument();
    type("/safe");
    fireEvent.click(screen.getByRole("option", { name: /Safe edit|safe-edit/ }));
    expect(props.unsent.current.picked).toEqual(["safe-edit"]);
    cleanup();
    render(<Composer {...props} />);
    expect(screen.getByText("notes.txt")).toBeInTheDocument();
    expect(props.unsent.current.picked).toEqual(["safe-edit"]);
    cleanup();
    render(<Composer {...props} mode="chat" />);
    expect(screen.getByText("notes.txt")).toBeInTheDocument();
    expect(props.unsent.current.picked).toEqual([]);
  });

  it("takes back a message that did not reach the server, in front of what was typed since then", async () => {
    const { props, box, type, enter } = setup();
    let written = justText("");
    vi.mocked(props.onSend).mockImplementation(() => void (written = { ...props.unsent.current }));
    fireEvent.change(screen.getByLabelText("Add files"), { target: { files: [new File(["y"], "notes.txt")] } });
    await screen.findByText("notes.txt");
    type("/plan the shop");
    enter();
    expect(props.onSend).toHaveBeenCalledWith("the shop", expect.objectContaining({ planMode: true }));
    expect(box).toHaveValue("");
    expect(screen.queryByText("notes.txt")).toBeNull();
    type("and then");
    cleanup();
    render(<Composer {...props} returned={{ id: 7, written }} />);
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue("/plan the shop\n\nand then");
    expect(screen.getByText("notes.txt")).toBeInTheDocument();
    cleanup();
    render(<Composer {...props} returned={{ id: 7, written }} />); // only once
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue("/plan the shop\n\nand then");
  });

  it("shrinks pictures but keeps their shape", () => {
    expect(fitInside(4000, 3000)).toEqual([1280, 960]);
    expect(fitInside(300, 5000)).toEqual([77, 1280]);
    expect(fitInside(640, 480)).toEqual([640, 480]);
  });
});

describe("speed under an answer", () => {
  const timing = {
    read_tokens: 1830,
    read_ms: 8600,
    first_token_ms: 8700,
    written_tokens: 184,
    write_ms: 29700,
    guessed_tokens: 0,
    estimated: false,
  };

  it("shows speed, length, first token, prompt and total time", () => {
    render(<AnswerStats timing={timing} />);
    const facts = [...screen.getByLabelText("Speed of this answer").children].map((c) => c.textContent);
    expect(facts).toEqual([
      "6.2 tok/s",
      "184 tokens",
      "8.7 s to first token",
      "prompt 1,830 tokens at 213 tok/s",
      "38.4 s total",
    ]);
  });

  it("tells how much App Engram helped", () => {
    render(<AnswerStats timing={{ ...timing, guessed_tokens: 92 }} />);
    expect(screen.getByText("6.2 tok/s")).toHaveAttribute("title", expect.stringContaining("92 of 184 tokens"));
  });

  it("marks a reading speed the app worked out itself, and leaves out what is unknown", () => {
    const { rerender } = render(<AnswerStats timing={{ ...timing, estimated: true }} />);
    expect(screen.getByText("prompt 1,830 tokens at ~213 tok/s")).toBeInTheDocument();
    rerender(
      <AnswerStats
        timing={{ ...timing, read_ms: null, first_token_ms: null, write_ms: null }}
      />,
    );
    expect(screen.getByLabelText("Speed of this answer")).toHaveTextContent(/^184 tokens$/);
  });
});

describe("approvals", () => {
  const prompt: PermissionPrompt = {
    request_id: "r",
    action: "fs_edit",
    target: "/p/src/app.py",
    summary: "",
    diff_preview: "--- a\n+++ b\n@@ -1,2 +1,2 @@\n-VERSION = 1\n+VERSION = 2\n x\n",
    risk_level: "normal",
  };

  it("names the file, counts the changes and passes the answer on", () => {
    const onResolve = vi.fn();
    render(<PermissionCard prompt={prompt} project="/p" onResolve={onResolve} />);
    expect(screen.getByText("Edit src/app.py?")).toBeInTheDocument();
    expect(screen.getByText("+1")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Allow this file in session" }));
    expect(onResolve).toHaveBeenLastCalledWith("session");
    fireEvent.click(screen.getByRole("button", { name: "Deny…" }));
    fireEvent.change(screen.getByPlaceholderText(/instead/), { target: { value: "use v3" } });
    fireEvent.click(screen.getByRole("button", { name: "Deny" }));
    expect(onResolve).toHaveBeenLastCalledWith("deny", "use v3");
  });

  it("hides session and always buttons for sensitive file edits", () => {
    render(
      <PermissionCard
        prompt={{
          ...prompt,
          action: "fs_edit",
          target: "/p/.env",
          risk_level: "sensitive",
        }}
        project="/p"
        onResolve={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: "Approve once" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /in session/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Always allow" })).toBeNull();
  });

  it("shows a command in full and says why it asks", () => {
    render(
      <PermissionCard
        prompt={{
          ...prompt,
          action: "cmd_exec",
          target: "cat .env",
          diff_preview: null,
          risk_level: "sensitive",
          summary: "Run `cat .env` (reads a protected file)",
        }}
        project="/p"
        onResolve={vi.fn()}
      />,
    );
    expect(screen.getByText("cat .env")).toBeInTheDocument();
    expect(screen.getByText("reads a protected file")).toBeInTheDocument();
  });

  it("shows Python that cannot be locked in, and asks about it every time", () => {
    const code = "import csv\nprint(4 + 7)";
    render(
      <PermissionCard
        prompt={{ ...prompt, action: "cmd_exec", target: code, diff_preview: null, risk_level: "unwalled" }}
        project="/p"
        onResolve={vi.fn()}
      />,
    );
    expect(screen.getByText("Run this Python code?")).toBeInTheDocument();
    expect(screen.getByText(/print\(4 \+ 7\)/)).toHaveTextContent("import csv print(4 + 7)");
    expect(screen.getByText(/could also read or change your other files/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve once" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /in session|Always allow/ })).toBeNull();
  });

  it("shows the server, the tool and everything an extra tool gets", () => {
    const onResolve = vi.fn();
    render(
      <PermissionCard
        prompt={{
          ...prompt,
          action: "mcp_tool",
          target: "calendar/add_event",
          diff_preview: null,
          arguments: { title: "Dentist", guests: '[\n  "ann@example.com"\n]' },
        }}
        project="/p"
        onResolve={onResolve}
      />,
    );
    expect(screen.getByText("Use add_event from calendar?")).toBeInTheDocument();
    expect(screen.getAllByRole("term").map((e) => e.textContent)).toEqual(["title", "guests"]);
    expect(screen.getAllByRole("definition").map((e) => e.textContent)).toEqual(["Dentist", '[\n  "ann@example.com"\n]']);
    expect(screen.getByText(/The app cannot check what it does/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Always allow" }));
    expect(onResolve).toHaveBeenLastCalledWith("always");
  });
});

const turn = (over: Partial<LiveTurn>): LiveTurn => ({
  controller: new AbortController(),
  timeline: [],
  answer: { kind: "assistant", id: "a", parts: [], notices: [] },
  stage: "reading",
  startedAt: performance.now(),
  stageStartedAt: performance.now(),
  step: 1,
  permissionPrompt: null,
  ...over,
});

describe("progress while the model reads", () => {
  it("shows the exact progress the engine reports", () => {
    render(<TurnStatus turn={turn({ progress: { fraction: 0.62, secondsLeft: 9 } })} />);
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "62");
    expect(screen.getByRole("status")).toHaveTextContent("Reading your message62% · about 9 s left");
  });

  it("estimates it from the last reading speed otherwise", () => {
    const stageStartedAt = performance.now() - 5000;
    render(<TurnStatus turn={turn({ stageStartedAt, expectedSeconds: 20 })} />);
    expect(screen.getByRole("status")).toHaveTextContent("25% · about 15 s left");
  });

  it("shows a model being loaded first", () => {
    const loading = (fraction: number | null) =>
      turn({ stage: "loading", loading: { model: "Qwen AgentWorld 35B", fraction } });
    const { rerender } = render(<TurnStatus turn={loading(null)} />);
    expect(screen.getByRole("status")).toHaveTextContent(/^Loading Qwen AgentWorld 35B$/);
    rerender(<TurnStatus turn={loading(0.45)} />);
    expect(screen.getByRole("status")).toHaveTextContent("Loading Qwen AgentWorld 35B45%");
  });

  it("shows a moving bar when nothing is known yet", () => {
    const { rerender } = render(<TurnStatus turn={turn({ step: 2, reads: "the task" })} />);
    expect(screen.getByRole("progressbar")).not.toHaveAttribute("aria-valuenow");
    expect(screen.getByRole("status")).toHaveTextContent("Reading the results");
    rerender(<TurnStatus turn={turn({ reads: "the task" })} />);
    expect(screen.getByRole("status")).toHaveTextContent("Reading the task");
    rerender(<TurnStatus turn={turn({ stage: "app", label: "Running the tests" })} />);
    expect(screen.getByRole("status")).toHaveTextContent(/^Running the tests\d+ s$/);
  });
});

describe("what the model is doing", () => {
  const after = (tool: string, target = "", lines = 0) =>
    applyTurnEvent(turn({ stage: "thinking" }), { type: "tool_writing", data: { tool, target, lines } }, performance.now());

  it("names the file that is being written, and how long it is so far", () => {
    const { rerender } = render(<TurnStatus turn={after("edit", "todo.py", 57)} />);
    expect(screen.getByRole("status")).toHaveTextContent(/^Writing todo\.py · 57 lines\d+ s$/);
    rerender(<TurnStatus turn={after("run")} />);
    expect(screen.getByRole("status")).toHaveTextContent("Writing a command");
    rerender(<TurnStatus turn={after("edit")} />); // the name of the file has not arrived yet
    expect(screen.getByRole("status")).toHaveTextContent("Thinking");
  });

  it("says nothing about the memory of a service on the internet", () => {
    const reading = (kv_status: string | null) =>
      applyTurnEvent(turn({ kvStatus: "Warm" }), { type: "status", data: { stage: "prefill", label: "", kv_status } }, performance.now());
    const { rerender } = render(<TurnStatus turn={reading("Warm")} />);
    expect(screen.getByText("KV Warm")).toBeInTheDocument();
    rerender(<TurnStatus turn={reading(null)} />);
    expect(screen.queryByText(/^KV/)).toBeNull();
  });

  it("does not count the lines of a text without line breaks", () => {
    expect([1, 2, 30].map(showAll)).toEqual(["Show all", "Show all 2 lines", "Show all 30 lines"]);
  });
});

describe("conversation", () => {
  const timeline: TimelineEntry[] = [
    { kind: "user", id: "1", messageId: 1, text: "first", attachments: [] },
    { kind: "assistant", id: "2", parts: [{ kind: "text", text: "one" }], notices: [] },
    { kind: "user", id: "3", messageId: 3, text: "second", attachments: [] },
    { kind: "assistant", id: "4", parts: [{ kind: "text", text: "two" }], notices: [], cutOff: true },
  ];
  const setup = (over: Partial<Parameters<typeof Conversation>[0]> = {}) => {
    const actions = {
      undoEdit: vi.fn(),
      resend: vi.fn(),
      continueAnswer: vi.fn(),
      resolvePermission: vi.fn(),
      loadAttachment: vi.fn(),
    };
    render(
      <Conversation
        timeline={timeline}
        live={null}
        project="/p"
        canRewrite
        actions={actions}
        empty={null}
        {...over}
      />,
    );
    return actions;
  };

  it("retries the last answer and sends an edited question again", () => {
    const actions = setup();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(actions.resend).toHaveBeenLastCalledWith(timeline[2], "second");
    fireEvent.click(screen.getAllByRole("button", { name: "Edit message" })[0]);
    const box = screen.getByRole("textbox", { name: "Edit message" });
    fireEvent.change(box, { target: { value: "better" } });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(actions.resend).toHaveBeenLastCalledWith(timeline[0], "better");
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(actions.continueAnswer).toHaveBeenCalled();
  });

  it("says why the app ended an answer, and only the last one can go on", () => {
    const ended = (id: string, stopped: string): TimelineEntry => ({
      kind: "assistant", id, parts: [], notices: [], stopped,
    });
    const actions = setup({
      timeline: [timeline[0], ended("2", "Stopped after 60 steps."), timeline[2], ended("4", "Stopped, because it was going in circles.")],
    });
    expect(screen.getByText("Stopped after 60 steps.")).toBeInTheDocument();
    expect(screen.getByText("Stopped, because it was going in circles.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(actions.continueAnswer).toHaveBeenCalledOnce();
  });

  it("follows the end also when much is added at once, until the reader scrolls up", () => {
    const line = (id: string): TimelineEntry => ({ kind: "divider", id, text: `Task ${id}` });
    const show = (count: number) => (
      <Conversation
        timeline={Array.from({ length: count }, (_, i) => line(String(i)))}
        live={null}
        project="/p"
        canRewrite={false}
        actions={{} as never}
        empty={null}
      />
    );
    const { container, rerender } = render(show(1));
    const area = container.querySelector(".chat-scroll")!;
    let height = 1000;
    Object.defineProperties(area, { scrollHeight: { get: () => height }, clientHeight: { get: () => 500 } });
    area.scrollTop = 500;
    fireEvent.scroll(area);
    height = 1300; // grew before the browser told about the last scrolling
    fireEvent.scroll(area);
    rerender(show(2));
    expect(area.scrollTop).toBe(1300);
    area.scrollTop = 600;
    fireEvent.scroll(area);
    rerender(show(3));
    expect(area.scrollTop).toBe(600);
  });

  it("cannot rewrite history in Code, where files were already changed", () => {
    setup({ canRewrite: false });
    expect(screen.queryByRole("button", { name: /Try again|Edit message/ })).toBeNull();
  });

  it("shows the changed lines of an edit and can undo it", () => {
    const output =
      "Edited `a.py` (+1 -1, snapshot=step_7).\n--- a/a.py\n+++ b/a.py\n@@ -1,1 +1,1 @@\n-x = 1\n+x = 2\n\nFresh anchors:\n1:5e| x = 2";
    const actions = setup({
      timeline: [
        {
          kind: "assistant",
          id: "1",
          notices: [],
          parts: [
            {
              kind: "tools",
              items: [
                {
                  call: { id: "e", name: "fs_edit", arguments: { path: "a.py" } },
                  result: { tool_call_id: "e", tool_name: "fs_edit", ok: true, output },
                },
              ],
            },
          ],
        },
      ],
    });
    fireEvent.click(screen.getByRole("button", { name: "Edited 1 file" }));
    fireEvent.click(screen.getByRole("button", { name: "Edit a.py" }));
    expect(screen.getByRole("figure", { name: "Changes" })).toHaveTextContent(/^1−x = 11\+x = 2$/);
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(actions.undoEdit).toHaveBeenCalledWith(7);
  });

  it("shows the change of an edit that the model does not get to see", () => {
    const items = [
      {
        call: { id: "e", name: "edit", arguments: { path: "a.py" } },
        result: {
          tool_call_id: "e",
          tool_name: "edit",
          ok: true,
          output: "Edited `a.py` (+1 -1, snapshot=step_7).",
          diff: "--- a/a.py\n+++ b/a.py\n@@ -1,1 +1,1 @@\n-x = 1\n+x = 2\n",
        },
      },
    ];
    setup({ timeline: [{ kind: "assistant", id: "1", notices: [], parts: [{ kind: "tools", items }] }] });
    fireEvent.click(screen.getByRole("button", { name: "Edited 1 file" }));
    fireEvent.click(screen.getByRole("button", { name: "Edit a.py" }));
    expect(screen.getByRole("figure", { name: "Changes" })).toHaveTextContent(/^1−x = 11\+x = 2$/);
    expect(screen.getByRole("button", { name: "Undo" })).toBeInTheDocument();
  });

  it("says on the step that the saved file has a mistake, without calling it failed", () => {
    const output =
      "Edited `a.py` (+1 -1, snapshot=step_7).\nThe file is saved, but line 3 is not valid Python: expected ':'. Repair it now.\n3: def f()";
    const items = [
      {
        call: { id: "e", name: "edit", arguments: { path: "a.py" } },
        result: { tool_call_id: "e", tool_name: "edit", ok: true, output },
      },
    ];
    setup({ timeline: [{ kind: "assistant", id: "1", notices: [], parts: [{ kind: "tools", items }] }] });
    fireEvent.click(screen.getByRole("button", { name: "Edited 1 file" }));
    expect(screen.getByRole("button", { name: /Edit a.py/ })).toHaveTextContent("has a mistake");
    fireEvent.click(screen.getByRole("button", { name: /Edit a.py/ }));
    expect(screen.getByText("Line 3 is not valid Python: expected ':'.")).toBeInTheDocument();
    expect(screen.queryByText("failed")).toBeNull();
  });

  it("does not claim steps that failed", () => {
    const failed = (id: string, name: string) => ({
      call: { id, name, arguments: { path: "a.py" } },
      result: { tool_call_id: id, tool_name: name, ok: false, output: "", error: "missing" },
    });
    const items = [failed("1", "fs_read"), failed("2", "fs_edit")];
    setup({ timeline: [{ kind: "assistant", id: "1", notices: [], parts: [{ kind: "tools", items }] }] });
    expect(screen.getByRole("button", { name: /steps/ })).toHaveTextContent("2 steps2 failed");
  });

  it("does not claim an edit before it was approved", () => {
    const call = { id: "e", name: "fs_edit", arguments: { path: "src/app.py" } };
    setup({
      live: turn({
        stage: "approval",
        answer: { kind: "assistant", id: "a", notices: [], parts: [{ kind: "tools", items: [{ call }] }] },
      }),
    });
    expect(screen.getByRole("button", { name: /Edit src\/app\.py/ })).toBeInTheDocument();
    expect(screen.queryByText(/edited 1 file/i)).toBeNull();
  });
});

describe("first screen", () => {
  const props = {
    mode: "chat" as const,
    project: "/p",
    notes: null,
    onOpenProject: vi.fn(),
    onSetUp: vi.fn(),
    onShowNotes: vi.fn(),
    firstSetup: <p>Everything with one click</p>,
  };

  it("leads somebody without a model or a server to one", () => {
    const { rerender } = render(<Welcome {...props} missing="model" />);
    expect(screen.getByText("Everything with one click")).toBeInTheDocument();

    rerender(<Welcome {...props} missing="server" />);
    fireEvent.click(screen.getByRole("button", { name: "Choose another server" }));
    expect(props.onSetUp).toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Use the app's own engine" })).toBeNull();

    const onUseOwnEngine = vi.fn();
    rerender(<Welcome {...props} missing="server" onUseOwnEngine={onUseOwnEngine} />);
    fireEvent.click(screen.getByRole("button", { name: "Use the app's own engine" }));
    expect(onUseOwnEngine).toHaveBeenCalledOnce();

    rerender(<Welcome {...props} missing={null} name="Sam" model="Tiny Talker is ready on this computer." />);
    expect(screen.getByRole("heading", { name: /^Good (morning|afternoon|evening), Sam$/ })).toBeInTheDocument();
    expect(screen.getByText("Tiny Talker is ready on this computer.")).toBeInTheDocument();
  });

  it("greets by the time of the day, with the name if there is one", () => {
    expect([4, 9, 14, 20].map((hour) => greeting(undefined, hour))).toEqual([
      "Good evening",
      "Good morning",
      "Good afternoon",
      "Good evening",
    ]);
    expect(greeting("Sam", 9)).toBe("Good morning, Sam");
  });

  it("offers ways to begin that fit the mode", () => {
    const onIdea = vi.fn();
    window.localStorage.setItem("harnass_look", "rooms");
    const { rerender } = render(<Ideas mode="chat" onIdea={onIdea} onDesigns={vi.fn()} />);
    expect(screen.queryByText("The app comes in eight designs.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Quiz me" }));
    expect(onIdea).toHaveBeenCalledWith("Ask me five questions, one by one, about ");
    rerender(<Ideas mode="code" onIdea={onIdea} onDesigns={vi.fn()} />);
    expect(screen.getAllByRole("button").map((b) => b.querySelector(".idea-name")?.textContent)).toEqual([
      "Explain this project",
      "Fix a bug",
      "Add a feature",
      "Write tests",
    ]);
  });

  it("says that there are designs until one was chosen or kept", () => {
    window.localStorage.removeItem("harnass_look");
    const onDesigns = vi.fn();
    render(<Ideas mode="chat" onIdea={vi.fn()} onDesigns={onDesigns} />);
    fireEvent.click(screen.getByRole("button", { name: "Choose one" }));
    expect(onDesigns).toHaveBeenCalledOnce();
    expect(screen.getByText("The app comes in eight designs.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Keep this one" }));
    expect(screen.queryByText("The app comes in eight designs.")).toBeNull();
    expect(window.localStorage.getItem("harnass_look")).toBe("rooms");
  });

  it("shows the notes of the project in Code mode, and the way to another one", () => {
    render(<Welcome {...props} mode="code" notes={{ file: "AGENTS.md", tokens: 41 }} missing={null} />);
    fireEvent.click(screen.getByRole("button", { name: "AGENTS.md" }));
    expect(props.onShowNotes).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole("button", { name: "Work on another project" }));
    expect(props.onOpenProject).toHaveBeenCalledOnce();
  });
});

describe("sidebar", () => {
  const session = (id: string, title: string, extra: Partial<SessionInfo> = {}) =>
    ({ id, title, workspace_root: "/w/shop", chat_only: false, pinned: false, updated_at: new Date().toISOString(), ...extra }) as SessionInfo;
  const setup = (over: Partial<Parameters<typeof Sidebar>[0]> = {}) => {
    const props = {
      mode: "code" as const,
      screen: "code" as const,
      onChangeScreen: vi.fn(),
      modelsNav: null,
      sessions: [
        session("1", "Fix login"),
        session("2", "Dark mode", { workspace_root: "/w/site" }),
        session("3", "Trip ideas", { chat_only: true, workspace_root: "/chats" }),
        session("4", "Old recipe", { chat_only: true, workspace_root: "/chats", updated_at: "2020-05-05T10:00:00Z" }),
      ],
      activeSessionId: "1",
      liveStatus: { "2": "approval" as const },
      jobProgress: { "2": "2 of 8" },
      projects: ["/w/shop", "/w/site"],
      project: "/w/shop",
      engineCard: null,
      skillsOpen: false,
      theme: "light" as const,
      onSearch: vi.fn(async () => [{ session_id: "4", snippet: "…two eggs" }]),
      onOpen: vi.fn(),
      onNew: vi.fn(),
      onLabel: vi.fn(),
      onDelete: vi.fn(),
      onOpenProject: vi.fn(),
      onDeleteProject: vi.fn(),
      onOpenSkills: vi.fn(),
      onOpenSettings: vi.fn(),
      user: null,
      onOpenProfile: vi.fn(),
      onToggleTheme: vi.fn(),
      onHide: vi.fn(),
      ...over,
    };
    render(<Sidebar {...props} />);
    return props;
  };

  it("shows who the user is at the bottom, once a name is given", () => {
    setup();
    expect(screen.queryByTitle("Open your profile")).toBeNull();
    cleanup();
    const props = setup({ user: { full: "Sam Rivera", initials: "SR" } });
    fireEvent.click(screen.getByRole("button", { name: "Sam Rivera" }));
    expect(props.onOpenProfile).toHaveBeenCalled();
  });

  it("keeps the bar with the screens when the list is hidden", () => {
    const props = setup({ open: false, model: { state: "loading", share: 0.4, title: "Tiny Talker: Loading 40%" } });
    expect(screen.queryByRole("complementary", { name: "Sidebar" })).toBeNull();
    expect(screen.getByRole("img", { name: "Tiny Talker: Loading 40%" })).toHaveClass("loading");
    const code = screen.getByRole("tab", { name: "Code" });
    expect(code).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(code, { key: "ArrowDown" });
    expect(props.onChangeScreen).toHaveBeenLastCalledWith("models");
    fireEvent.keyDown(code, { key: "ArrowUp" });
    expect(props.onChangeScreen).toHaveBeenLastCalledWith("research");
    fireEvent.click(screen.getByRole("button", { name: "Settings" }));
    expect(props.onOpenSettings).toHaveBeenCalledOnce();
  });

  it("keeps chats out of the project list and puts sessions under their project", () => {
    setup();
    const site = screen.getByRole("region", { name: "Project site" });
    expect(within(site).getByRole("button", { name: "Dark mode" })).toBeInTheDocument();
    expect(within(site).queryByText("Fix login")).toBeNull();
    expect(within(site).getByRole("img", { name: "Waiting for your approval" })).toBeInTheDocument();
    expect(screen.queryByText("Trip ideas")).toBeNull();
  });

  it("shows in which project the new session is", () => {
    const props = setup({ activeSessionId: null, projects: ["/w/shop", "/w/site", "/w/tests"], project: "/w/tests" });
    const part = (name: string) => within(screen.getByRole("region", { name: `Project ${name}` }));
    const folder = (name: string) => part(name).getByRole("button", { name });
    const started = () => part("tests").queryByText("New session");
    expect(started()?.closest("[aria-current=page]")).toHaveClass("active");
    expect(folder("tests")).toHaveAttribute("aria-current", "true");
    expect(folder("shop")).not.toHaveAttribute("aria-current");

    // Closed, the folder itself is marked. Whoever starts something in it sees it again
    fireEvent.click(folder("tests"));
    expect(started()).toBeNull();
    expect(folder("tests").parentElement).toHaveClass("active");
    fireEvent.click(part("tests").getByRole("button", { name: "New session in tests" }));
    expect(started()).toBeInTheDocument();
    expect(folder("tests").parentElement).not.toHaveClass("active");
    expect(props.onNew).toHaveBeenLastCalledWith("/w/tests");
  });

  it("goes to an empty project with one click, and does not show it as open", () => {
    const props = setup({ projects: ["/w/shop", "/w/tests"] });
    const empty = within(screen.getByRole("region", { name: "Project tests" })).getByRole("button", { name: "tests" });
    expect(empty).not.toHaveAttribute("aria-expanded");
    fireEvent.click(empty);
    expect(props.onNew).toHaveBeenLastCalledWith("/w/tests");
    expect(screen.queryByText("New session", { selector: ".session-title" })).toBeNull(); // another session is open
  });

  it("shows how far a long job came", () => {
    setup();
    const site = screen.getByRole("region", { name: "Project site" });
    expect(within(site).getByText("2 of 8")).toHaveAttribute("title", "2 of 8 tasks are finished");
    expect(within(screen.getByRole("region", { name: "Project shop" })).queryByText(/ of /)).toBeNull();
  });

  it("groups chats by day and also finds words inside them", async () => {
    setup({ mode: "chat", screen: "chat" });
    expect(within(screen.getByRole("region", { name: "Today" })).getByText("Trip ideas")).toBeInTheDocument();
    expect(screen.queryByText("Fix login")).toBeNull();
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "eggs" } });
    expect(await screen.findByText("…two eggs")).toBeInTheDocument();
    expect(screen.queryByText("Trip ideas")).toBeNull();
  });

  it("keeps pinned chats at the top, and pinned sessions first in their project", () => {
    const pinned = [
      session("1", "Fix login"),
      session("2", "Tidy up", { pinned: true, updated_at: "2020-05-05T10:00:00Z" }),
      session("3", "Trip ideas", { chat_only: true }),
      session("4", "Old recipe", { chat_only: true, pinned: true, updated_at: "2020-05-05T10:00:00Z" }),
    ];
    const names = () => [...document.querySelectorAll(".session-title")].map((e) => e.textContent);
    setup({ sessions: pinned });
    expect(names()).toEqual(["Tidy up", "Fix login"]);
    cleanup();
    const props = setup({ sessions: pinned, mode: "chat", screen: "chat" });
    expect(names()).toEqual(["Old recipe", "Trip ideas"]);
    const top = within(screen.getByRole("region", { name: "Pinned" }));
    expect(top.getByRole("button", { name: "Pinned Old recipe" })).toBeInTheDocument();
    fireEvent.click(top.getByRole("button", { name: "More for Old recipe" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Unpin" }));
    expect(props.onLabel).toHaveBeenLastCalledWith("4", { pinned: false });
    fireEvent.click(screen.getByRole("button", { name: "More for Trip ideas" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Pin" }));
    expect(props.onLabel).toHaveBeenLastCalledWith("3", { pinned: true });
  });

  it("gives a session another name with Enter or a click elsewhere, but not with Escape", () => {
    const props = setup();
    const rename = (name: string, end: (field: HTMLElement) => void) => {
      fireEvent.click(screen.getByRole("button", { name: "More for Fix login" }));
      fireEvent.click(screen.getByRole("menuitem", { name: "Rename" }));
      const field = screen.getByRole("textbox", { name: "New name for Fix login" });
      expect(field).toHaveFocus();
      expect(field).toHaveValue("Fix login");
      fireEvent.change(field, { target: { value: name } });
      end(field);
      expect(screen.queryByRole("textbox", { name: /^New name/ })).toBeNull();
      expect(screen.getByRole("button", { name: "Fix login" })).toHaveFocus();
    };
    const outside = vi.fn();
    window.addEventListener("keydown", (e) => e.key === "Escape" && !e.defaultPrevented && outside(), { once: true });
    rename("Something else", (field) => fireEvent.keyDown(field, { key: "Escape" }));
    expect(outside).not.toHaveBeenCalled(); // it would stop the answer
    rename("   ", (field) => fireEvent.keyDown(field, { key: "Enter" }));
    rename("Fix login", (field) => fireEvent.blur(field));
    expect(props.onLabel).not.toHaveBeenCalled();
    rename("  Login page ", (field) => {
      fireEvent.keyDown(field, { key: "Enter" });
      fireEvent.blur(field);
    });
    expect(props.onLabel).toHaveBeenCalledTimes(1);
    expect(props.onLabel).toHaveBeenLastCalledWith("1", { title: "Login page" });
    rename("Sign in", (field) => fireEvent.blur(field));
    expect(props.onLabel).toHaveBeenLastCalledWith("1", { title: "Sign in" });
  });

  it("asks once more before it deletes", async () => {
    const props = setup();
    fireEvent.click(screen.getByRole("button", { name: "Delete Fix login" }));
    expect(props.onDelete).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Keep Fix login" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete Fix login" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm delete Fix login" }));
    await waitFor(() => expect(props.onDelete).toHaveBeenCalledWith("1"));
  });
});

describe("settings", () => {
  const setup = (over: Partial<Harness> = {}, props: Partial<Parameters<typeof SettingsDialog>[0]> = {}) => {
    const h = {
      settings: {
        default_provider: "lmstudio",
        lmstudio_url: "http://localhost:1234",
        unsloth_url: "http://127.0.0.1:8888",
        unsloth_api_key_preview: "sk-…9f",
        custom_url: "http://127.0.0.1:8080",
        custom_api_key_preview: "none",
        soft_token_cap: 10000,
        rollover_floor_tokens: 2800,
        max_output_tokens: 3072,
        max_steps_per_turn: 60,
        max_skills: 5,
        rollover_mode: "auto",
        terminal_mode: "advanced",
        chat_instructions: "",
        profile_name: "",
        profile_call: "",
        profile_work: "",
        profile_in_code: true,
        profile_tokens: 0,
      },
      projectPrompts: { project_rules: "", project_brief: "A shop" },
      project: "/w/shop",
      provider: "lmstudio",
      models: [],
      modelsError: null,
      activeModelId: "m",
      rules: [{ id: 7, action: "cmd_exec", pattern: "npm test", workspace_root: "/w/shop" }],
      saveSettings: vi.fn(async () => {}),
      savePrompts: vi.fn(async () => {}),
      revokeRule: vi.fn(async () => {}),
      changeProvider: vi.fn(async () => {}),
      refreshModels: vi.fn(async () => {}),
      ...over,
    } as unknown as Harness;
    const updates: AppUpdates = {
      update: null, notice: null, install: null, inTheWay: null, stuck: false, dismiss: vi.fn(),
      read: vi.fn(async () => {}), check: vi.fn(), start: vi.fn(), cancel: vi.fn(), finish: vi.fn(),
    };
    const dialog = (now: Harness) => (
      <SettingsDialog h={now} updates={updates} section="profile" onClose={vi.fn()} onEnginePage={vi.fn()} onVoiceModels={vi.fn()} {...props} />
    );
    const { rerender } = render(dialog(h));
    again = (news) => rerender(dialog({ ...h, ...news } as Harness));
    return h;
  };
  /** Draws the window again, because the app has got something new from the server */
  let again: (news: object) => void = () => {};

  it("shows the project's own AGENTS.md and can leave it out", async () => {
    const projectPrompts = {
      project_rules: "",
      project_brief: "",
      workspace_root: "/w/shop",
      notes_file: "AGENTS.md",
      notes: "Run make test.",
      notes_tokens: 14,
      notes_shortened: true,
    };
    const h = setup({ projectPrompts } as unknown as Partial<Harness>);
    fireEvent.click(screen.getByRole("tab", { name: "This project" }));
    expect(screen.getByText("Run make test.")).toBeInTheDocument();
    expect(screen.getByText(/about 14 tokens.*The file is longer.*cannot change what the model may do/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("switch", { name: "Let the model read AGENTS.md" }));
    expect(screen.getByText(/The model does not get this/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(h.saveSettings).toHaveBeenCalledWith({ ignored_notes: ["/w/shop"] }));
  });

  it("shows the read chats on the disk, deletes them, and saves the switch and the limit", async () => {
    const state = { engine_can: true, used_bytes: 553e6, limit_bytes: 4e9, problem: "" };
    const client = {
      readChats: vi.fn(async () => state),
      deleteReadChats: vi.fn(async () => ({ ...state, used_bytes: 0 })),
    };
    const h = setup({ client } as unknown as Partial<Harness>);
    fireEvent.click(screen.getByRole("tab", { name: "Long chats" }));
    expect(await screen.findByText("In use now: 0.6 GB of at most 4.0 GB")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Delete all" }));
    expect(await screen.findByText("In use now: 0 MB of at most 4.0 GB")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Delete all" })).toBeDisabled();

    fireEvent.click(screen.getByRole("switch", { name: "Keep read chats on the disk" }));
    fireEvent.change(screen.getByLabelText("At most, in GB"), { target: { value: "12" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(h.saveSettings).toHaveBeenCalledWith({ keep_read_chats: false, keep_read_chats_gb: 12 }),
    );
  });

  it("says in one sentence that the engine cannot keep read chats", async () => {
    const state = { engine_can: false, used_bytes: 0, limit_bytes: 4e9, problem: "" };
    setup({ client: { readChats: vi.fn(async () => state) } } as unknown as Partial<Harness>);
    fireEvent.click(screen.getByRole("tab", { name: "Long chats" }));
    expect(await screen.findByText(/The engine in use cannot do this/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Engine page" })).toBeInTheDocument();
    expect(screen.getByText("In use now: 0 MB")).toBeInTheDocument();
  });

  it("changes how many steps one message may take", async () => {
    const h = setup();
    fireEvent.click(screen.getByRole("tab", { name: "General" }));
    const steps = within(screen.getByRole("radiogroup", { name: "Most steps for one message" }));
    expect(steps.getAllByRole("radio").map((b) => b.textContent)).toEqual(["30", "60", "150", "No limit"]);
    expect(steps.getByRole("radio", { checked: true })).toHaveTextContent("60");
    fireEvent.click(steps.getByRole("radio", { name: "No limit" }));
    // Every step costs money there, so there is no such choice
    const online = within(screen.getByRole("radiogroup", { name: "Most steps with an online model" }));
    expect(online.queryByRole("radio", { name: "No limit" })).toBeNull();
    fireEvent.click(online.getByRole("radio", { name: "150" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(h.saveSettings).toHaveBeenCalledWith({ max_steps_per_turn: 0, online_max_steps: 150 }));
  });

  it("keeps a number of steps that was typed in an older version", () => {
    const { settings } = setup();
    cleanup();
    setup({ settings: { ...settings!, max_steps_per_turn: 200 } });
    fireEvent.click(screen.getByRole("tab", { name: "General" }));
    const steps = within(screen.getByRole("radiogroup", { name: "Most steps for one message" }));
    expect(steps.getAllByRole("radio").map((b) => b.textContent)).toEqual(["30", "60", "150", "200", "No limit"]);
    expect(steps.getByRole("radio", { checked: true })).toHaveTextContent("200");
  });

  it("helps a model that goes in circles, until that is switched off", async () => {
    const h = setup();
    fireEvent.click(screen.getByRole("tab", { name: "General" }));
    const help = screen.getByRole("switch", { name: "Help a model that goes in circles" });
    expect(help).toBeChecked();
    fireEvent.click(help);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(h.saveSettings).toHaveBeenCalledWith({ help_when_stuck: false }));
  });

  it("changes how many skills go along with a message", async () => {
    const h = setup();
    fireEvent.click(screen.getByRole("tab", { name: "General" }));
    fireEvent.change(screen.getByLabelText("Most skills for one message"), { target: { value: "3" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(h.saveSettings).toHaveBeenCalledWith({ max_skills: 3 }));
  });

  it("turns the two checks of Code mode on and off", async () => {
    const h = setup();
    fireEvent.click(screen.getByRole("tab", { name: "General" }));
    const look = screen.getByRole("switch", { name: "Look over finished work again" });
    const tests = screen.getByRole("switch", { name: "Run the project's tests after an answer that changed files" });
    expect(look).toBeChecked();
    expect(tests).not.toBeChecked();
    fireEvent.click(look);
    fireEvent.click(tests);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(h.saveSettings).toHaveBeenCalledWith({ second_look: false, test_after_answer: true }));
  });

  it("sets with a slider from when on a chat is long, and keeps what is left shorter than that", async () => {
    const models = [{ model_id: "m", context_length: 8192, is_loaded: true }];
    const h = setup({ models } as unknown as Partial<Harness>);
    fireEvent.click(screen.getByRole("tab", { name: "Long chats" }));
    const size = screen.getByRole("textbox", { name: "Long means more than, in tokens" });
    const rest = screen.getByRole("textbox", { name: "Shorten it to about, in tokens" });
    expect([size, rest].map((f) => (f as HTMLInputElement).value)).toEqual(["10,000", "2,800"]);
    // More than the model can hold does no harm, and the app says so
    expect(screen.getByText(/context of 8,192 tokens.*shortened at 6,144/)).toBeInTheDocument();
    const slider = screen.getByRole("slider", { name: "Long means more than, in tokens slider" });
    fireEvent.change(slider, { target: { value: "0" } });
    fireEvent.pointerUp(slider);
    expect(size).toHaveValue("2,000");
    expect(rest).toHaveValue("1,333");
    expect(screen.queryByText(/context of 8,192/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(h.saveSettings).toHaveBeenCalledWith({ soft_token_cap: 2000 }));
    // Up again, and with it what stays. Otherwise a chat of a million tokens would shrink to almost nothing
    fireEvent.change(slider, { target: { value: "1000" } });
    fireEvent.pointerUp(slider);
    expect([size, rest].map((f) => (f as HTMLInputElement).value)).toEqual(["1,000,000", "280,000"]);
    // What somebody chose stays, and only gets smaller when it has to
    fireEvent.change(rest, { target: { value: "50000" } });
    fireEvent.blur(rest);
    fireEvent.change(size, { target: { value: "60,000" } });
    fireEvent.blur(size);
    expect([size, rest].map((f) => (f as HTMLInputElement).value)).toEqual(["60,000", "30,000"]);
    fireEvent.click(screen.getByRole("button", { name: "Back to standard for Long means more than, in tokens" }));
    expect(size).toHaveValue("10,000");
    expect(rest).toHaveValue("2,800");
  });

  it("says what a very long chat costs with an online service", () => {
    const price = { currency: "INR", read: 14, write: 55, cached: 0.25 };
    const at = (more: object) => ({ models: [{ model_id: "m", display_name: "DeepSeek", is_loaded: true, service: "Sarvam", ...more }] }) as unknown as Partial<Harness>;
    const texts = (more: object) => {
      setup(at(more));
      fireEvent.click(screen.getByRole("tab", { name: "Long chats" }));
      const found = [...document.querySelectorAll(".hint")].map((p) => p.textContent).join(" ");
      cleanup();
      return found;
    };
    expect(texts({ context_length: 1_048_576, price, long_chat: 40_000 })).toContain(
      "A chat with DeepSeek is shortened at 40,000 tokens, to about 11,200. Every message sends the whole chat again, so a longer one costs more. " +
        "Reading 40,000 tokens costs up to ₹0.56, and ₹0.01 while the service still remembers them.",
    );
    expect(texts({ context_length: 32_000, long_chat: 40_000 })).toContain("shortened at 24,000 tokens, to about 6,720, because it can hold 32,000.");
    expect(texts({ price: null, long_chat: 0 })).toMatch(/shortened at 10,000 tokens, to about 2,800\. Every message sends the whole chat again, so a longer one costs more\.$/);
    expect(texts({ price: { ...price, read: 0 }, long_chat: 40_000 })).not.toMatch(/costs/);
    expect(texts({ service: "", price: null })).not.toMatch(/sends the whole chat|A chat with/);
  });

  it("has a limit of its own for online models, which the app decides until somebody chooses one", async () => {
    const h = setup();
    fireEvent.click(screen.getByRole("tab", { name: "Long chats" }));
    const online = screen.getByRole("textbox", { name: "With online models, in tokens" });
    expect(online).toHaveValue("Auto");
    expect(screen.getByRole("slider", { name: "With online models, in tokens slider" })).toHaveAttribute("aria-valuetext", "Auto");
    fireEvent.change(online, { target: { value: "300000" } });
    fireEvent.blur(online);
    expect(online).toHaveValue("300,000");
    expect(screen.getByRole("textbox", { name: "Long means more than, in tokens" })).toHaveValue("10,000");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(h.saveSettings).toHaveBeenCalledWith({ online_token_cap: 300_000 }));
    fireEvent.click(screen.getByRole("button", { name: "Back to standard for With online models, in tokens" }));
    expect(online).toHaveValue("Auto");
  });

  it("says what a model will hold before it is loaded, and leads to the window that changes it", () => {
    const models = [{ model_id: "m", context_length: null, planned_context_length: 4096, is_loaded: false }];
    const onModelContext = vi.fn();
    setup({ models } as unknown as Partial<Harness>, { onModelContext });
    fireEvent.click(screen.getByRole("tab", { name: "Long chats" }));
    expect(screen.getByText(/context of 4,096 tokens.*shortened at 3,072/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Change what the model can hold" }));
    expect(onModelContext).toHaveBeenCalledOnce();
  });

  it("saves only what was changed, across pages", async () => {
    const h = setup();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    fireEvent.change(screen.getByLabelText("How do you like your answers, and what should the model know about you?"), { target: { value: "Be brief" } });
    fireEvent.click(screen.getByRole("tab", { name: "This project" }));
    fireEvent.change(screen.getByLabelText("Rules the model must follow"), { target: { value: "Run tests" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved")).toBeInTheDocument();
    expect(h.saveSettings).toHaveBeenCalledWith({ chat_instructions: "Be brief" });
    expect(h.savePrompts).toHaveBeenCalledWith({ project_rules: "Run tests", project_brief: "A shop" });
  });

  it("keeps what is changed while the last change is being saved", async () => {
    let saved = () => {};
    const h = setup({ saveSettings: vi.fn(() => new Promise<void>((done) => (saved = done))) });
    const name = screen.getByLabelText("Full name");
    const inCode = screen.getByRole("switch", { name: "Also in Code mode" });
    fireEvent.change(name, { target: { value: "Sam" } });
    fireEvent.click(inCode);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    fireEvent.change(name, { target: { value: "Samu" } });
    fireEvent.click(inCode);
    await act(async () => saved());
    expect(name).toHaveValue("Samu");
    expect(inCode).toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(h.saveSettings).toHaveBeenLastCalledWith({ profile_name: "Samu", profile_in_code: true });
    await act(async () => saved());
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  });

  it("keeps what is typed into the project's texts while they are being saved", async () => {
    let saved = () => {};
    setup({ savePrompts: vi.fn(() => new Promise<void>((done) => (saved = done))) });
    fireEvent.click(screen.getByRole("tab", { name: "This project" }));
    const rules = screen.getByLabelText("Rules the model must follow");
    const about = screen.getByLabelText("About this project");
    fireEvent.change(rules, { target: { value: "Run tests" } });
    fireEvent.change(about, { target: { value: "A shop for cats " } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    fireEvent.change(rules, { target: { value: "Run tests. Never push" } });
    again({ projectPrompts: { project_rules: "Run tests", project_brief: "A shop for cats" } });
    await act(async () => saved());
    expect(rules).toHaveValue("Run tests. Never push");
    expect(about).toHaveValue("A shop for cats"); // as it was saved, without the space
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });

  it("shows the texts of a project only when they are there, and nothing can be typed before", () => {
    setup();
    fireEvent.click(screen.getByRole("tab", { name: "This project" }));
    const about = screen.getByLabelText("About this project");
    expect(about).toHaveValue("A shop");
    again({ projectPrompts: null }); // another project was opened
    expect(about).toBeDisabled();
    expect(about).toHaveValue("");
    expect(screen.getByText("Reading the texts of this project.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    again({ projectPrompts: { project_rules: "", project_brief: "A game" } });
    expect(about).toBeEnabled();
    expect(about).toHaveValue("A game");
  });

  it("shows what went wrong and keeps the text", async () => {
    setup({
      saveSettings: vi.fn(async () => {
        throw new Error("The address is not valid.");
      }),
    });
    fireEvent.change(screen.getByLabelText("How do you like your answers, and what should the model know about you?"), { target: { value: "x" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("The address is not valid.")).toBeInTheDocument();
    expect(screen.getByLabelText("How do you like your answers, and what should the model know about you?")).toHaveValue("x");
  });

  it("counts the profile and can leave Code mode out", async () => {
    const h = setup();
    expect(screen.getByRole("tab", { name: "Profile" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText(/An empty profile adds no tokens.*only sent to the model server/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("What should the model call you?"), { target: { value: "Sam" } });
    fireEvent.click(screen.getByRole("switch", { name: "Also in Code mode" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(h.saveSettings).toHaveBeenCalledWith({ profile_call: "Sam", profile_in_code: false }));
  });

  const openSource = (over: Partial<Harness> = {}) => {
    const h = setup(over);
    fireEvent.click(screen.getByRole("tab", { name: "Model source" }));
    return h;
  };

  it("offers four sources, opens only the chosen one and says how it is", () => {
    openSource({ models: [{ model_id: "a" }, { model_id: "b" }] } as unknown as Partial<Harness>);
    expect(screen.getAllByRole("radio").map((r) => [r.getAttribute("aria-label"), (r as HTMLInputElement).checked])).toEqual([
      ["Built-in engine", false],
      ["LM Studio", true],
      ["Unsloth Studio", false],
      ["Cloud services", false],
    ]);
    expect(screen.getByRole("status")).toHaveTextContent("2 models");
    expect(screen.getByLabelText("Address")).toHaveValue("http://localhost:1234");
    expect(screen.queryByLabelText("Key")).toBeNull();
    expect(screen.queryByText(/OpenAI format/)).toBeNull();
  });

  it("says when the source does not answer", () => {
    openSource({ modelsError: "Connection refused" } as unknown as Partial<Harness>);
    expect(screen.getByRole("status")).toHaveTextContent("Does not answer");
  });

  it("takes a chosen source at once and saves it as the one default, without the Save button", async () => {
    const h = openSource();
    fireEvent.click(screen.getByRole("radio", { name: "Unsloth Studio" }));
    await waitFor(() => expect(h.saveSettings).toHaveBeenCalledWith({ default_provider: "unsloth" }));
    expect(h.saveSettings).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    expect(screen.queryByLabelText("Start new conversations with")).toBeNull();
  });

  it("moves the open conversation back to the saved default", async () => {
    const h = openSource({ provider: "unsloth" } as Partial<Harness>);
    expect(screen.getByLabelText("Key")).toHaveAttribute("placeholder", "Saved: sk-…9f");
    fireEvent.click(screen.getByRole("radio", { name: "LM Studio" }));
    await waitFor(() => expect(h.changeProvider).toHaveBeenCalledWith("lmstudio"));
    expect(h.saveSettings).not.toHaveBeenCalled();
  });

  it("leads to the engine page from the built-in engine", () => {
    openSource({ provider: "llamacpp" } as Partial<Harness>);
    expect(screen.getByRole("button", { name: "Engine and models" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Address")).toBeNull();
  });

  it("warns only when the address leads to another computer", () => {
    openSource({ provider: "openai_compat" } as Partial<Harness>);
    const warning = "Your chats are sent to this address.";
    const address = screen.getByLabelText("Address");
    for (const [typed, remote] of [
      ["https://api.example.com/v1", true],
      ["http://localhost:8080", false],
      ["http://127.0.0.1:8080", false],
      ["http://[::1]:8080", false],
      ["http://192.168.1.20:8080", true],
      ["http://127.example.com", true],
      ["", false],
    ] as const) {
      fireEvent.change(address, { target: { value: typed } });
      expect(screen.queryByText(warning) !== null, typed).toBe(remote);
    }
  });

  it("looks for the models again when a saved address or key changed", async () => {
    let found = () => {};
    const refreshModels = vi.fn(() => new Promise<void>((done) => (found = done)));
    const h = openSource({ refreshModels } as Partial<Harness>);
    fireEvent.change(screen.getByLabelText("Address"), { target: { value: "http://localhost:4321" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(refreshModels).toHaveBeenCalledTimes(1));
    expect(h.saveSettings).toHaveBeenCalledWith({ lmstudio_url: "http://localhost:4321" });
    expect(screen.getByText("Looking")).toBeInTheDocument();
    found();
    expect(await screen.findByText("0 models")).toBeInTheDocument();
  });

  it("says that a key stays with its old address, and can remove it", () => {
    const h = openSource({ provider: "unsloth" } as unknown as Partial<Harness>);
    const stays = /belongs to the old address and is not sent to the new one/;
    fireEvent.change(screen.getByLabelText("Address"), { target: { value: "http://localhost:9999" } }); // still this computer
    expect(screen.queryByText(stays)).toBeNull();
    fireEvent.change(screen.getByLabelText("Address"), { target: { value: "https://models.example.org" } });
    expect(screen.getByText(stays)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Key"), { target: { value: "sk-new" } });
    expect(screen.queryByText(stays)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Remove the saved key" }));
    expect(h.saveSettings).toHaveBeenCalledExactlyOnceWith({ unsloth_api_key: "" });
  });

  it("shows the footer only when there is something to say, and can discard", async () => {
    const h = setup();
    expect(screen.queryByText("Not saved yet")).toBeNull();
    expect(screen.queryByRole("button", { name: "Discard" })).toBeNull();
    const name = screen.getByLabelText("Full name");
    fireEvent.change(name, { target: { value: "Sam" } });
    fireEvent.click(screen.getByRole("tab", { name: "This project" }));
    fireEvent.change(screen.getByLabelText("Rules the model must follow"), { target: { value: "Run tests" } });
    expect(screen.getByText("Not saved yet")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(screen.getByLabelText("Rules the model must follow")).toHaveValue("");
    expect(screen.queryByText("Not saved yet")).toBeNull();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    fireEvent.click(screen.getByRole("tab", { name: "Profile" }));
    expect(screen.getByLabelText("Full name")).toHaveValue("");
    expect(h.saveSettings).not.toHaveBeenCalled();
    expect(h.savePrompts).not.toHaveBeenCalled();
  });

  it("says Saved for two seconds, then the footer goes", async () => {
    vi.useFakeTimers();
    try {
      setup();
      fireEvent.change(screen.getByLabelText("Full name"), { target: { value: "Sam" } });
      await act(async () => fireEvent.click(screen.getByRole("button", { name: "Save" })));
      expect(screen.getByText("Saved")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
      act(() => void vi.advanceTimersByTime(2000));
      expect(screen.queryByText("Saved")).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("lists saved permissions and takes them back", () => {
    const h = setup();
    fireEvent.click(screen.getByRole("tab", { name: "Permissions" }));
    fireEvent.click(screen.getByRole("button", { name: "Stop allowing npm test" }));
    expect(h.revokeRule).toHaveBeenCalledWith(7);
  });
});

describe("names", () => {
  const names = (profile_name: string, profile_call = "") =>
    userNames({ profile_name, profile_call } as RuntimeSettingsResponse);

  it("greets by the chosen name, or else by the first one", () => {
    expect(names("Sam Rivera")).toEqual({ full: "Sam Rivera", greeting: "Sam", initials: "SR" });
    expect(names("Sam Rivera", "Sammy")?.greeting).toBe("Sammy");
    expect(names("", "sam")).toEqual({ full: "sam", greeting: "sam", initials: "S" });
    expect(names("  ")).toBeNull();
  });
});
