import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useRef, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { type HarnassClient, type Job, type JobTask, Refused, type SessionInfo, type SseEvent } from "../api/client";
import { DetailsPanel } from "../features/details/DetailsPanel";
import { JobPanel } from "../features/job/JobPanel";
import type { LiveTurn } from "../state/liveTurn";
import type { Harness } from "../state/useHarness";
import { useJob } from "../state/useJob";
import type { RunTurn } from "../state/useTurns";
import { aJob, aTask } from "./samples";

const POINT = { id: "p", label: "Before task 1", created_at: "2026-12-23T09:00:00Z", kind: "git", step_id: 0 } as const;

/** A stand-in for the server that keeps one job. A stream stays open until `end` is called. */
function aServer(first: Job | null) {
  let job = first;
  let next = 100;
  const listeners: ((ev: SseEvent) => void)[] = [];
  let end = () => {};
  const stream = (onEvent: (ev: SseEvent) => void) => {
    listeners.push(onEvent);
    return new Promise<void>((done) => (end = done));
  };
  const put = (change: Partial<Job>) => (job = { ...job!, ...change });
  const client = {
    getJob: vi.fn(async () => job),
    changeJob: vi.fn(async (_id: string, body: { tasks: Partial<JobTask>[]; check_command: string }) =>
      put({
        check_command: body.check_command,
        can_undo: false,
        tasks: body.tasks.map((t) => ({ ...(job!.tasks.find((old) => old.id === t.id) ?? aTask(`t${next++}`)), ...t })),
      }),
    ),
    makeJob: vi.fn((_id: string, _body: object, onEvent: (ev: SseEvent) => void) => stream(onEvent)),
    runJob: vi.fn((_id: string, _body: object, onEvent: (ev: SseEvent) => void) => stream(onEvent)),
    skipJobTask: vi.fn(async (_id: string, taskId: string) => {
      const tasks = job!.tasks.map((t) => (t.id === taskId ? { ...t, status: "skipped" as const } : t));
      return put({ status: tasks.some((t) => t.status === "open") ? "paused" : "done", tasks });
    }),
    previewJobBack: vi.fn(async () => ({ restores: ["a.py"], deletes: [] as string[], note: "", opens: [] as string[] })),
    goBackInJob: vi.fn(async () => ({
      job: put({ status: "paused", can_undo: true }), restored: ["a.py", "b.py"], deleted: ["c.py"], note: "",
    })),
    undoJobBack: vi.fn(async () => ({ job: put({ can_undo: false }), restored: [], deleted: [], note: "" })),
    deleteJob: vi.fn(async () => void (job = null)),
  };
  return {
    client,
    put,
    /** An event of the open stream */
    say: (change: Partial<Job>) =>
      act(async () => listeners.at(-1)!({ type: "job", data: put(change) })),
    end: () => act(async () => end()),
  };
}

const screenProps = {
  mode: "code", terminalMode: "accept_edits", stop: vi.fn(), updateSession: vi.fn(), setBanner: vi.fn(),
  refreshInspector: vi.fn(),
};
const report = vi.fn();
/** What has to happen before a stream can begin, such as saving a new session */
let prepare: Promise<void> | undefined;

/** The panel with the real state behind it. */
function Screen({
  client, prompt, answering, ...over
}: { client: unknown; prompt?: boolean; answering?: boolean } & Partial<Record<string, unknown>>) {
  const session = useRef({ id: "s1", chat_only: false } as SessionInfo).current;
  const now = useRef({ client: client as HarnassClient, activeSession: session });
  const [live, setLive] = useState(false);
  const runTurn = useRef<RunTurn>(async (_question, ask) => {
    setLive(true);
    await prepare;
    const { signal } = new AbortController();
    const asking = { api: now.current.client, session, contextLength: 8192, signal, onEvent: () => {}, changeQuestion: () => {} };
    await ask(asking).catch((err) => report("s1", err));
    setLive(false);
    return null;
  }).current;
  const job = useJob({ now, sessionId: "s1", live, runTurn, report });
  const turn = live || answering ? ({ job: live, permissionPrompt: prompt ? {} : null } as LiveTurn) : null;
  const h = { ...screenProps, ...over, activeSession: session, job, live: turn } as unknown as Harness;
  return (
    <>
      <JobPanel h={h} />
      <output aria-label="progress">{job.progress.s1}</output>
      <output aria-label="others">{JSON.stringify(job.progress)}</output>
      <button type="button" onClick={() => void job.make("Build a shop")}>
        make
      </button>
      <button type="button" onClick={() => void job.loadNewest(over.sessions as SessionInfo[])}>
        restart
      </button>
    </>
  );
}

const THREE = [
  aTask("t1", { title: "Read the notes", details: "Only look" }),
  aTask("t2", { title: "Add the store" }),
  aTask("t3", { title: "Write the help" }),
];
async function setup(job: Job | null, over: Record<string, unknown> = {}) {
  const server = aServer(job);
  render(<Screen client={server.client} {...over} />);
  if (job) await screen.findByRole(job.status === "planning" ? "status" : "list", undefined);
  return { ...server, body: () => server.client.changeJob.mock.lastCall?.[1] };
}
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const field = (name: string) => screen.getByRole("textbox", { name });
const type = (name: string, value: string) => fireEvent.change(field(name), { target: { value } });
const erase = async (name: string) => {
  fireEvent.click(button(`Delete ${name}`));
  await act(async () => void fireEvent.click(button(`Confirm delete ${name}`)));
};
const titles = () => screen.getAllByRole("textbox", { name: /^Title/ }).map((t) => (t as HTMLTextAreaElement).value);
const signs = () => screen.getAllByRole("img").map((s) => s.getAttribute("aria-label"));

beforeEach(() => {
  vi.clearAllMocks();
  prepare = undefined;
});
afterEach(() => {
  vi.useRealTimers();
});

describe("a list that is ready", () => {
  it("says how a long job begins while there is none, and is the first tab in Code only", () => {
    const h = {
      ...screenProps, activeSession: null, live: null, snapshots: [], telemetry: null, modelContext: 0, longFrom: 10_000, settings: null,
      job: { current: null },
    } as unknown as Harness;
    render(<DetailsPanel h={h} tab="tasks" onSelectTab={() => {}} onClose={() => {}} />);
    expect(screen.getAllByRole("tab")[0]).toHaveAccessibleName("Tasks");
    expect(screen.getByText(/^For a big piece of work, switch on Long job/)).toBeInTheDocument();
    cleanup();
    render(<DetailsPanel h={{ ...h, mode: "chat" }} tab="tasks" onSelectTab={() => {}} onClose={() => {}} />);
    expect(screen.getByText("0 of 10,000 tokens")).toBeInTheDocument(); // the panel that is there instead
    expect(screen.queryByRole("tab", { name: "Tasks" })).toBeNull();
  });

  it("saves what is changed by itself, without spaces at the ends", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { client, body } = await setup(aJob({ tasks: THREE, check_command: "pytest" }));
    type("Title of task 2", "Add a store ");
    type("Details of task 2", "As JSON");
    type("Check after each task with", "pytest -q");
    expect(client.changeJob).not.toHaveBeenCalled();
    await act(() => vi.advanceTimersByTimeAsync(700));
    expect(client.changeJob).toHaveBeenCalledOnce();
    expect(body()).toEqual({
      check_command: "pytest -q",
      tasks: [
        { id: "t1", title: "Read the notes", details: "Only look", depends_on: [] },
        { id: "t2", title: "Add a store", details: "As JSON", depends_on: [] },
        { id: "t3", title: "Write the help", details: "", depends_on: [] },
      ],
    });
    // The space stays on screen, or the next word would stick to the last one
    expect(field("Title of task 2")).toHaveValue("Add a store ");
  });

  it("adds a task, which keeps the focus while it gets its ID", async () => {
    const { client, body } = await setup(aJob({ tasks: THREE }));
    fireEvent.click(button("Add a task"));
    const title = field("Title of task 4");
    expect(title).toHaveFocus();
    type("Title of task 4", "Search");
    type("Details of task 4", "In all notes");
    fireEvent.blur(field("Details of task 4"));
    await waitFor(() => expect(client.changeJob).toHaveBeenCalledOnce());
    expect(body()?.tasks[3]).toEqual({ title: "Search", details: "In all notes", depends_on: [] });
    await act(async () => {});
    expect(field("Title of task 4")).toBe(title);
    type("Title of task 4", "Search in notes");
    fireEvent.blur(title);
    await waitFor(() => expect(client.changeJob).toHaveBeenCalledTimes(2));
    expect(body()?.tasks[3]).toEqual({ id: "t100", title: "Search in notes", details: "In all notes", depends_on: [] });
  });

  it("keeps what is typed while the list is being saved", async () => {
    const { client, body, put } = await setup(aJob({ tasks: THREE }));
    let answer = () => {};
    client.changeJob.mockImplementationOnce(async (_id, sent) => {
      await new Promise<void>((done) => (answer = done));
      return put({ tasks: sent.tasks.map((t, i) => ({ ...THREE[i], ...t })) });
    });
    type("Title of task 1", "First");
    fireEvent.blur(field("Title of task 1"));
    await waitFor(() => expect(client.changeJob).toHaveBeenCalledOnce());
    type("Title of task 1", "First and more");
    fireEvent.blur(field("Title of task 1"));
    await act(async () => answer());
    await waitFor(() => expect(client.changeJob).toHaveBeenCalledTimes(2));
    expect(body()?.tasks[0]).toMatchObject({ id: "t1", title: "First and more" });
    expect(field("Title of task 1")).toHaveValue("First and more");
  });

  it("moves and deletes tasks with the keyboard, and the focus goes along", async () => {
    const { client, body } = await setup(aJob({ tasks: THREE }));
    expect(button("Move up Read the notes")).toBeDisabled();
    expect(button("Move down Write the help")).toBeDisabled();
    fireEvent.click(button("Move down Read the notes"));
    expect(titles()).toEqual(["Add the store", "Read the notes", "Write the help"]);
    expect(button("Move down Read the notes")).toHaveFocus();
    fireEvent.click(document.activeElement!);
    // It cannot go further down, so the other button takes over
    expect(button("Move up Read the notes")).toHaveFocus();
    fireEvent.click(button("Delete Write the help"));
    expect(titles()).toHaveLength(3);
    expect(button("Confirm delete Write the help")).toHaveFocus();
    fireEvent.click(button("Keep Write the help"));
    expect(button("Delete Write the help")).toHaveFocus();
    await erase("Write the help");
    expect(titles()).toEqual(["Add the store", "Read the notes"]);
    expect(field("Title of task 2")).toHaveFocus();
    fireEvent.blur(document.activeElement!);
    await waitFor(() => expect(client.changeJob).toHaveBeenCalled());
    expect(body()?.tasks.map((t) => t.id)).toEqual(["t2", "t1"]);
    await erase("Add the store");
    await erase("Read the notes");
    expect(button("Add a task")).toHaveFocus();
    expect(button("Start")).toBeDisabled();
  });

  it("wants a title for every task, but leaves out a row where nothing was written", async () => {
    const { client, body } = await setup(aJob({ tasks: THREE }));
    fireEvent.click(button("Add a task"));
    field("Title of task 1").focus();
    fireEvent.click(button("Add a task"));
    expect(titles()).toHaveLength(4);
    expect(field("Title of task 4")).toHaveFocus();
    expect(screen.getByText(/^3 tasks\./)).toBeInTheDocument();
    expect(screen.getByLabelText("progress")).toHaveTextContent("0 of 3");
    expect(button("Start")).toBeEnabled();
    fireEvent.blur(field("Title of task 4"));
    await waitFor(() => expect(client.changeJob).toHaveBeenCalledOnce());
    expect(body()?.tasks).toHaveLength(3);
    expect(titles()).toHaveLength(4);
    client.changeJob.mockClear();
    type("Title of task 1", " ");
    expect(screen.getByText("Every task needs a title.")).toBeInTheDocument();
    expect(button("Start")).toBeDisabled();
    fireEvent.blur(field("Title of task 1"));
    await act(async () => {});
    expect(client.changeJob).not.toHaveBeenCalled();
    // Enter ends the title instead of adding a line to it
    type("Title of task 1", "Again");
    field("Title of task 1").focus();
    fireEvent.keyDown(field("Title of task 1"), { key: "Enter" });
    expect(field("Title of task 1")).not.toHaveFocus();
    await waitFor(() => expect(client.changeJob).toHaveBeenCalledOnce());
  });

  it("sets what a task waits for with boxes, and saves it", async () => {
    const { client, body } = await setup(aJob({ tasks: [THREE[0], { ...THREE[1], depends_on: ["t1"] }, THREE[2]] }));
    const opener = button("What this waits for: Write the help");
    fireEvent.click(opener);
    expect(opener).toHaveAttribute("aria-expanded", "true");
    const boxes = () => within(screen.getByRole("group", { name: "Task 3 waits for" })).getAllByRole("checkbox");
    expect(boxes().map((box) => (box as HTMLInputElement).labels?.[0].textContent)).toEqual(["1. Read the notes", "2. Add the store"]);
    fireEvent.click(boxes()[0]);
    fireEvent.click(boxes()[1]);
    expect(screen.getByText("Waits for tasks 1 and 2")).toBeInTheDocument();
    fireEvent.click(boxes()[0]);
    expect(boxes().map((box) => (box as HTMLInputElement).checked)).toEqual([false, true]);
    fireEvent.blur(boxes()[1]);
    await waitFor(() => expect(client.changeJob).toHaveBeenCalled());
    expect(body()?.tasks.map((t) => t.depends_on)).toEqual([[], ["t1"], ["t2"]]);
    fireEvent.keyDown(boxes()[1], { key: "Escape" });
    expect(screen.queryByRole("group")).toBeNull();
    expect(opener).toHaveFocus();
    // A task that goes away is waited for no more
    await erase("Add the store");
    fireEvent.blur(document.activeElement!);
    await waitFor(() => expect(body()?.tasks.map((t) => t.depends_on)).toEqual([[], []]));
  });

  it("refuses a circle, also through others, and says why", async () => {
    const [one, two, three] = THREE;
    const { client } = await setup(aJob({ tasks: [one, { ...two, depends_on: ["t1"] }, { ...three, depends_on: ["t2"] }] }));
    fireEvent.click(button("What this waits for: Read the notes"));
    const box = screen.getByRole("checkbox", { name: "3. Write the help (waits for this one)" });
    expect(box).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(box);
    expect(box).not.toBeChecked();
    expect(within(screen.getByRole("group")).getByRole("status")).toHaveTextContent(
      "Task 3 waits for task 1 already. If task 1 waited for it too, neither could start.",
    );
    fireEvent.blur(box);
    await act(async () => {});
    expect(client.changeJob).not.toHaveBeenCalled();
  });

  it("says what no \"Waits for\" at all means", async () => {
    await setup(aJob({ tasks: THREE }));
    fireEvent.click(button("What this waits for: Write the help"));
    expect(screen.getByText("Nothing is set for any task, so they go one after the other.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("checkbox", { name: "1. Read the notes" }));
    expect(screen.getByText(/A task that waits for nothing goes on even if another one fails\.$/)).toBeInTheDocument();
    cleanup();
    await setup(aJob({ status: "failed", free_order: true, tasks: [aTask("t1", { title: "One", status: "failed" }), THREE[1]] }));
    fireEvent.click(button("What this waits for: Add the store"));
    expect(screen.queryByText(/one after the other/)).toBeNull();
  });

  it("keeps what is set while the list is being saved, and offers only tasks that the server knows", async () => {
    const { client, body } = await setup(aJob({ tasks: THREE }));
    let answer = () => {};
    const slow = client.changeJob.getMockImplementation()!;
    client.changeJob.mockImplementationOnce(async (id, sent) => {
      await new Promise<void>((done) => (answer = done));
      return slow(id, sent);
    });
    fireEvent.click(button("Add a task"));
    type("Title of task 4", "Search");
    fireEvent.click(button("What this waits for: Write the help"));
    expect(screen.getAllByRole("checkbox")).toHaveLength(2); // the new one has no ID yet
    fireEvent.blur(field("Title of task 4"));
    await waitFor(() => expect(client.changeJob).toHaveBeenCalledOnce());
    fireEvent.click(screen.getByRole("checkbox", { name: "1. Read the notes" }));
    await act(async () => answer());
    expect(screen.getByRole("checkbox", { name: "1. Read the notes" })).toBeChecked();
    expect(screen.getAllByRole("checkbox")).toHaveLength(3);
    fireEvent.blur(field("Title of task 4"));
    await waitFor(() => expect(body()?.tasks[2].depends_on).toEqual(["t1"]));
  });

  it("stops at 20 tasks", async () => {
    await setup(aJob({ tasks: Array.from({ length: 20 }, (_, i) => aTask(`t${i}`)) }));
    expect(button("Add a task")).toBeDisabled();
  });

  it("saves the last change before it starts, and does not start without it", async () => {
    const { client } = await setup(aJob({ tasks: THREE }));
    type("Title of task 1", "Look at the notes");
    client.changeJob.mockRejectedValueOnce(new Error("Disk full"));
    fireEvent.click(button("Start"));
    await waitFor(() => expect(report).toHaveBeenCalledWith("s1", new Error("Disk full")));
    expect(client.runJob).not.toHaveBeenCalled();
    fireEvent.click(button("Start"));
    await waitFor(() => expect(client.runJob).toHaveBeenCalledOnce());
    expect(client.changeJob).toHaveBeenCalledTimes(2);
    expect(client.runJob.mock.lastCall?.[1]).toEqual({ engine_context_length: 8192 });
  });

  it("says that it waits at every change, or cannot change anything, and offers a way out", async () => {
    await setup(aJob({ tasks: THREE }), { terminalMode: "advanced" });
    expect(screen.getByText("The job will wait for you at every change.")).toBeInTheDocument();
    expect(button("Start")).toBeEnabled();
    fireEvent.click(button("Accept edits"));
    expect(screenProps.updateSession).toHaveBeenCalledWith({ terminal_mode: "accept_edits" });
    cleanup();
    await setup(aJob({ tasks: THREE }), { terminalMode: "basic" });
    expect(button("Start")).toBeDisabled();
    expect(button("Accept edits")).toBeInTheDocument();
    cleanup();
    await setup(aJob({ tasks: THREE }));
    expect(screen.queryByRole("button", { name: "Accept edits" })).toBeNull();
  });

  it("asks before the list is removed", async () => {
    const { client } = await setup(aJob({ tasks: THREE }));
    fireEvent.click(button("Remove the list"));
    expect(screen.getByText("Remove the list? The files stay as they are.")).toBeInTheDocument();
    expect(button("Keep it")).toHaveFocus();
    fireEvent.click(button("Keep it"));
    fireEvent.click(button("Remove the list"));
    fireEvent.click(button("Remove"));
    expect(await screen.findByText(/^For a big piece of work/)).toBeInTheDocument();
    expect(client.deleteJob).toHaveBeenCalledWith("s1");
  });
});

describe("a job at work", () => {
  const begun = aTask("t0", {
    title: "Read the notes", status: "done", tries: 1, save_point: POINT, result: "It has three commands.", check: "All tests pass.",
  });
  const second = (over: Partial<JobTask>) => aTask("t2", { title: "Add the store", save_point: POINT, ...over });

  it("writes the list first, then waits for Start", async () => {
    const { client, say, end } = await setup(null);
    let prepared = () => {};
    prepare = new Promise((done) => (prepared = done));
    fireEvent.click(button("make"));
    // At once, also while a new session is still being saved
    expect(await screen.findByText("Writing the task list")).toBeInTheDocument();
    expect(client.makeJob).not.toHaveBeenCalled();
    await act(async () => prepared());
    expect(screen.getByText("Writing the task list")).toBeInTheDocument();
    expect(client.makeJob.mock.lastCall?.slice(0, 2)).toEqual(["s1", { goal: "Build a shop", engine_context_length: 8192 }]);
    await say({ ...aJob({ tasks: THREE, status: "ready" }) });
    await end();
    expect(screen.getByText("3 tasks. Change what you like, then press Start.")).toBeInTheDocument();
    expect(screen.getByLabelText("progress")).toHaveTextContent("0 of 3");
  });

  it("lets the user write the tasks when the planning was stopped", async () => {
    const server = aServer(aJob({ status: "paused" }));
    render(<Screen client={server.client} />);
    expect(await screen.findByText("Add the tasks, then press Start.")).toBeInTheDocument();
    expect(button("Start")).toBeDisabled();
    fireEvent.click(button("Add a task"));
    type("Title of task 1", "Read the notes");
    expect(button("Start")).toBeEnabled();
  });

  it("shows how far it is, and what the tests said", async () => {
    const { client, say, end } = await setup(aJob({ tasks: THREE }));
    fireEvent.click(button("Start"));
    await waitFor(() => expect(client.runJob).toHaveBeenCalled());
    // It says so at once, before the server has answered
    expect(button("Pause")).toBeEnabled();
    const updated_at = new Date(Date.now() - 65_000).toISOString();
    await say({
      status: "running", worked_seconds: 700, updated_at,
      tasks: [begun, second({ status: "running", tries: 2, check: "1 test fails: test_total." }), THREE[2]],
    });
    expect(signs()).toEqual(["Done", "Running", "Open"]);
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "1");
    expect(screen.getByText("1 of 3", { selector: "strong" })).toBeInTheDocument();
    expect(screen.getByText("12 min")).toBeInTheDocument();
    const rows = screen.getAllByRole("listitem");
    expect(rows[0]).toHaveTextContent("It has three commands.All tests pass.");
    expect(rows[1]).toHaveTextContent("Try 2 of 31 test fails: test_total.");
    // Nothing can be changed or taken back while the files are being changed
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(button("Go back to before this: Read the notes")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Remove the list" })).toBeNull();
    fireEvent.click(button("Pause"));
    expect(screenProps.stop).toHaveBeenCalledOnce();
    expect(button("Pausing")).toBeDisabled();
    await say({ status: "paused", tasks: [begun, second({ tries: 1 }), THREE[2]] });
    await end();
    expect(button("Continue")).toBeEnabled();
    expect(screen.getByText("Paused")).toBeInTheDocument();
    // What is done stays as it is, the rest can be changed
    expect(titles()).toEqual(["Add the store", "Write the help"]);
    expect(button("Move up Add the store")).toBeDisabled();
  });

  it("shows what is true when the job was started, or removed, in another window", async () => {
    const { client, put } = await setup(aJob({ tasks: THREE }));
    put({ status: "running" });
    const refused = new Refused("The job is running. Pause it first.", 409);
    client.changeJob.mockRejectedValueOnce(refused);
    type("Title of task 1", "Look at the notes");
    fireEvent.blur(field("Title of task 1"));
    await waitFor(() => expect(button("Pause")).toBeInTheDocument());
    expect(report).toHaveBeenCalledWith("s1", refused);
    expect(screen.getByText("Read the notes")).toBeInTheDocument();
    cleanup();
    const other = await setup(aJob({ status: "failed", tasks: [second({ status: "failed" })] }));
    await other.client.deleteJob();
    other.client.skipJobTask.mockRejectedValueOnce(new Refused("This session has no job.", 404));
    fireEvent.click(button("Skip this task"));
    expect(await screen.findByText(/^For a big piece of work/)).toBeInTheDocument();
    expect(screenProps.setBanner).toHaveBeenCalledWith("This session has no job.");
  });

  it("waits while a normal message is answered", async () => {
    await setup(aJob({ status: "paused", can_undo: true, tasks: [begun, ...THREE] }), { answering: true });
    for (const name of ["Continue", "Undo", "Go back to before this: Read the notes"]) {
      expect(button(name)).toBeDisabled();
    }
  });

  it("keeps the running task in sight", async () => {
    const shown: string[] = [];
    Element.prototype.scrollIntoView = function () {
      shown.push(this.querySelector(".task-title")?.textContent ?? "");
    };
    const { client, say } = await setup(aJob({ tasks: THREE }));
    fireEvent.click(button("Start"));
    await waitFor(() => expect(client.runJob).toHaveBeenCalled());
    await say({ status: "running", tasks: [second({ status: "running" }), THREE[2]] });
    await say({ status: "running", tasks: [second({ status: "running", tries: 2 }), THREE[2]] });
    await say({ status: "running", tasks: [second({ status: "done" }), { ...THREE[2], status: "running" }] });
    expect(shown).toEqual(["Add the store", "Write the help"]);
  });

  it("does not pause at the second half of a double click on Start", async () => {
    const { client } = await setup(aJob({ tasks: THREE }));
    fireEvent.click(button("Start"), { detail: 1 });
    await waitFor(() => expect(button("Pause")).toBeEnabled());
    fireEvent.click(button("Pause"), { detail: 2 });
    expect(screenProps.stop).not.toHaveBeenCalled();
    expect(client.runJob).toHaveBeenCalledOnce();
  });

  it("says when the running task waits for an approval", async () => {
    const { client, say } = await setup(aJob({ tasks: THREE }), { prompt: true });
    fireEvent.click(button("Start"));
    await waitFor(() => expect(client.runJob).toHaveBeenCalled());
    await say({ status: "running", tasks: [second({ status: "running", tries: 1 })] });
    expect(screen.getByRole("listitem")).toHaveTextContent("Waiting for your approval");
  });

  it("asks again for a job that works without telling this window, until it is paused", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { client, put } = await setup(aJob({ status: "running", tasks: [begun, ...THREE] }));
    const before = client.getJob.mock.calls.length;
    await act(() => vi.advanceTimersByTimeAsync(800));
    expect(client.getJob.mock.calls.length).toBeGreaterThan(before);
    put({ status: "paused" });
    await act(() => vi.advanceTimersByTimeAsync(800));
    expect(button("Continue")).toBeInTheDocument();
    const calls = client.getJob.mock.calls.length;
    await act(() => vi.advanceTimersByTimeAsync(3000));
    expect(client.getJob.mock.calls.length).toBe(calls);
  });

  it("finds out what is true when a stream breaks or is refused", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { client } = await setup(aJob({ status: "paused", tasks: [begun, ...THREE] }));
    client.runJob.mockRejectedValueOnce(new Error("The server is gone"));
    fireEvent.click(button("Continue"));
    await waitFor(() => expect(button("Pause")).toBeInTheDocument());
    await act(() => vi.advanceTimersByTimeAsync(800));
    expect(report).toHaveBeenCalledWith("s1", new Error("The server is gone"));
    expect(button("Continue")).toBeEnabled();
  });

  it("waits after a task that did not work, to try it again or to skip it", async () => {
    const failed = second({ status: "failed", tries: 3, check: "1 test fails: test_total." });
    const { client } = await setup(
      aJob({ status: "failed", tasks: [begun, failed, THREE[2]], note: "Task 2 did not work out." }),
    );
    expect(screen.getByText("Task 2 did not work out.")).toBeInTheDocument();
    expect(signs()).toEqual(["Done", "Failed", "Open"]);
    // Its text can be changed, which may be all it needs
    expect(titles()).toEqual(["Add the store", "Write the help"]);
    fireEvent.click(button("Skip this task"));
    await waitFor(() => expect(client.skipJobTask).toHaveBeenCalledWith("s1", "t2"));
    await waitFor(() => expect(client.runJob).toHaveBeenCalled()); // goes on with the next one
    expect(signs()).toEqual(["Done", "Skipped", "Open"]);
    expect(screen.getByLabelText("progress")).toHaveTextContent("2 of 3");
    cleanup();
    const last = await setup(aJob({ status: "failed", tasks: [begun, failed] }));
    fireEvent.click(button("Skip this task"));
    expect(await screen.findByText(/^1 task done, 1 skipped, in /)).toBeInTheDocument();
    expect(last.client.runJob).not.toHaveBeenCalled();
    cleanup();
    const again = await setup(aJob({ status: "failed", tasks: [begun, failed] }));
    fireEvent.click(button("Try again"));
    await waitFor(() => expect(again.client.runJob).toHaveBeenCalled());
  });

  it("says which task is skipped when more than one did not work", async () => {
    const failed = (id: string) => aTask(id, { status: "failed", tries: 3, started_at: "2026-12-23T09:00:00Z" });
    const { client } = await setup(aJob({ status: "failed", tasks: [begun, failed("t1"), aTask("t2"), failed("t3")] }));
    fireEvent.click(button("Skip task 2"));
    await waitFor(() => expect(client.skipJobTask).toHaveBeenCalledWith("s1", "t1"));
  });

  it("shows what a task waits for, and which tasks cannot start because one failed", async () => {
    const failed = second({ status: "failed", tries: 3 });
    const blocked = aTask("t3", { status: "blocked", depends_on: ["t2"], blocked_reason: "Waits for task 2, which failed." });
    const after = aTask("t4", { depends_on: ["t3", "t0"] });
    const done = aTask("t5", { status: "done", depends_on: ["t0"] });
    await setup(aJob({ status: "failed", tasks: [begun, failed, blocked, after, done], note: "Task 2 did not work out." }));
    expect(signs()).toEqual(["Done", "Failed", "Blocked", "Open", "Done"]);
    expect(screen.getByText("Waits for task 2, which failed.")).toBeInTheDocument();
    expect(screen.getByText("Waits for task 3")).toBeInTheDocument(); // the first is done
    expect(screen.getAllByText(/^Waits for/)).toHaveLength(2); // a finished task waits for nothing any more
  });

  it("skips a blocked task after saying what that means, and waits for the user then", async () => {
    const failed = second({ status: "failed", tries: 3 });
    const blocked = aTask("t3", { title: "Write the help", status: "blocked", depends_on: ["t2"], blocked_reason: "Waits for task 2, which failed." });
    const behind = [aTask("t4", { depends_on: ["t3"] }), aTask("t5", { depends_on: ["t3", "t2"] })];
    const { client } = await setup(aJob({ status: "failed", tasks: [begun, failed, blocked, ...behind], note: "Task 2 did not work out." }));
    expect(screen.getByText("If you skip task 2, tasks 3 and 5 go on without it.")).toBeInTheDocument();
    fireEvent.click(button("Skip this task: Write the help"));
    expect(screen.getByText("Skip task 3? It counts as finished then, so tasks 4 and 5 go on without it.")).toBeInTheDocument();
    expect(button("Keep it")).toHaveFocus();
    fireEvent.click(button("Keep it"));
    expect(client.skipJobTask).not.toHaveBeenCalled();
    expect(button("Skip this task: Write the help")).toHaveFocus();
    fireEvent.click(document.activeElement!);
    await act(async () => void fireEvent.click(button("Skip it")));
    expect(client.skipJobTask).toHaveBeenCalledExactlyOnceWith("s1", "t3");
    expect(signs()).toEqual(["Done", "Failed", "Skipped", "Open", "Open"]);
    expect(screen.getByText("Goes on without task 3, which was skipped")).toBeInTheDocument();
    expect(screen.getByText("Waits for task 2. Goes on without task 3, which was skipped")).toBeInTheDocument();
    expect(screen.getByText("Write the help").closest("li")).toHaveFocus();
    expect(client.runJob).not.toHaveBeenCalled(); // the failed one is still there to decide about
  });

  it("does not let the list be changed while it runs", async () => {
    await setup(aJob({ status: "running", tasks: [begun, second({ status: "running" }), aTask("t3", { depends_on: ["t2"] })] }));
    expect(screen.queryByRole("button", { name: /What this waits for|Skip/ })).toBeNull();
    expect(screen.getByText("Waits for task 2")).toBeInTheDocument();
  });

  it("knows after a restart which sessions wait with a job", async () => {
    const waits = aJob({ status: "paused", tasks: [begun, second({}), THREE[2]] });
    const sessions = ["s2", "s3", "s4"].map((id) => ({
      id,
      chat_only: id === "s3",
      active_kind: id === "s4" ? "job" : "",
    }));
    const { client } = await setup(null, { sessions });
    client.getJob.mockClear();
    client.getJob.mockImplementation((async (id: string) => (id === "s4" ? { ...waits, session_id: id } : null)) as never);
    fireEvent.click(button("restart"));
    await waitFor(() => expect(screen.getByLabelText("others")).toHaveTextContent('{"s4":"1 of 3"}'));
    expect(client.getJob.mock.calls).toEqual([["s4"]]);
  });

  it("sums up a finished job in one line", async () => {
    await setup(aJob({ status: "done", worked_seconds: 4325, tasks: [begun, second({ status: "done" })] }));
    expect(screen.getByText("2 tasks done in 1 h 12 min")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Start|Continue|Pause|Add a task/ })).toBeNull();
    expect(screen.queryByRole("progressbar")).toBeNull();
    expect(screen.getByLabelText("progress")).toBeEmptyDOMElement();
    cleanup();
    await setup(aJob({ status: "done", worked_seconds: 50, tasks: [begun, second({ status: "skipped" })] }));
    expect(screen.getByText("1 task done, 1 skipped, in 50 s")).toBeInTheDocument();
    cleanup();
    const note = "All tasks are done. The tasks are not checked. pytest is missing.";
    await setup(aJob({ status: "done", tasks: [begun, second({ status: "done" })], note }));
    expect(screen.getByText("The tasks are not checked. pytest is missing.")).toBeInTheDocument();
  });
});

describe("going back", () => {
  const tasks = [aTask("t1", { title: "Read the notes", status: "done", save_point: POINT }), aTask("t2")];
  const open = async (job = aJob({ status: "paused", tasks })) => {
    const server = await setup(job);
    fireEvent.click(button("Go back to before this: Read the notes"));
    return { ...server, dialog: within(await screen.findByRole("dialog")) };
  };

  it("shows what will happen, at most 8 names of each kind", async () => {
    const server = aServer(aJob({ status: "paused", tasks }));
    server.client.previewJobBack.mockResolvedValueOnce({
      restores: Array.from({ length: 13 }, (_, i) => `src/${i}.py`),
      deletes: ["new.py"],
      note: "Files over 50 MB are not saved: film.mp4.",
      opens: ["Read the notes"],
    });
    render(<Screen client={server.client} />);
    fireEvent.click(await screen.findByRole("button", { name: /^Go back to before this/ }));
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByRole("button", { name: "Go back" })).toBeDisabled();
    expect(await dialog.findByText("src/7.py")).toBeInTheDocument();
    expect(dialog.queryByText("src/8.py")).toBeNull();
    expect(dialog.getByText("and 5 more")).toBeInTheDocument();
    expect(dialog.getByText("new.py")).toBeInTheDocument();
    expect(dialog.getByText("Files over 50 MB are not saved: film.mp4.")).toBeInTheDocument();
    expect(dialog.getByText("This task is open again.")).toBeInTheDocument();
    expect(dialog.getByText("Files that you made since then are removed too. You can undo this.")).toBeInTheDocument();
    fireEvent.click(dialog.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(server.client.goBackInJob).not.toHaveBeenCalled();
  });

  it("names the tasks that are open again, because these need not be the ones below", async () => {
    const server = aServer(aJob({ status: "paused", tasks }));
    server.client.previewJobBack.mockResolvedValueOnce({ restores: ["a.py"], deletes: [], note: "", opens: ["Add the store", "Read the notes"] });
    render(<Screen client={server.client} />);
    fireEvent.click(await screen.findByRole("button", { name: /^Go back to before this/ }));
    const dialog = within(screen.getByRole("dialog"));
    expect(await dialog.findByText("These tasks are open again: “Add the store”, “Read the notes”.")).toBeInTheDocument();
  });

  it("goes back, and can take that back as long as nothing else was done", async () => {
    const { client, dialog } = await open();
    await dialog.findByText("a.py");
    fireEvent.click(dialog.getByRole("button", { name: "Go back" }));
    expect(await screen.findByText("You went back: 2 files changed back, 1 file removed.")).toBeInTheDocument();
    expect(client.goBackInJob).toHaveBeenCalledWith("s1", "t1");
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(button("Undo"));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Undo" })).toBeNull());
    expect(client.undoJobBack).toHaveBeenCalledWith("s1");
  });

  it("only says that new files disappear where that is so", async () => {
    const point = { ...POINT, kind: "edits" } as const;
    const { dialog } = await open(aJob({ status: "paused", tasks: [{ ...tasks[0], save_point: point }] }));
    expect(await dialog.findByText("You can undo this.")).toBeInTheDocument();
  });

  it("offers Undo again after the app was closed", async () => {
    await setup(aJob({ status: "paused", tasks, can_undo: true }));
    expect(screen.getByText("You went back. The files are as they were then.")).toBeInTheDocument();
    expect(button("Undo")).toBeInTheDocument();
  });

  it("stays open and says why when it does not work", async () => {
    const { client, dialog } = await open();
    await dialog.findByText("a.py");
    client.goBackInJob.mockRejectedValueOnce(new Error("The save point is gone."));
    fireEvent.click(dialog.getByRole("button", { name: "Go back" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("The save point is gone.");
    expect(dialog.getByRole("button", { name: "Go back" })).toBeEnabled();
  });
});
