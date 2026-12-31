import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Composer, justText } from "../features/composer/Composer";
import { TaskList } from "../features/job/TaskList";
import { SettingsDialog } from "../features/settings/SettingsDialog";
import type { AppUpdates } from "../features/updates/useAppUpdate";
import { applyTurnEvent, newTurn } from "../state/liveTurn";
import type { Harness } from "../state/useHarness";
import { aJob, aTask } from "./samples";

function box(mode: "code" | "chat" = "code") {
  const onSend = vi.fn();
  const nothing = () => {};
  render(
    <Composer
      mode={mode} busy={false} placeholder="" modelMenu={null} webEnabled={false} terminalMode="advanced" canSeeImages
      jobProblem={null} draft={null} unsent={{ current: justText("") }} skills={[]} onFindSkill={async () => []}
      onFindFiles={async () => []} onToggleWeb={nothing} onChangeTerminalMode={nothing} onStop={nothing} onSlash={nothing}
      onSend={onSend}
    />,
  );
  const send = (text: string) => {
    const area = screen.getByRole("textbox", { name: "Message" });
    fireEvent.change(area, { target: { value: text } });
    fireEvent.keyDown(area, { key: "Enter" });
  };
  return { onSend, send };
}

describe("how carefully the work is checked", () => {
  it("is chosen for the next messages beside the permissions, and is as in the settings before", () => {
    const { onSend, send } = box();
    send("Add a login");
    expect(onSend.mock.calls[0][1].checks).toBeUndefined();
    fireEvent.click(screen.getByRole("button", { name: "Checks: your usual level" }));
    fireEvent.click(screen.getByRole("menuitemradio", { name: /^Deep/ }));
    expect(screen.getByRole("button", { name: "Checks: Deep" })).toBeInTheDocument();
    send("Add a login");
    expect(onSend.mock.calls[1][1].checks).toBe("deep");
  });

  it("is not offered in Chat mode", () => {
    box("chat");
    expect(screen.queryByRole("button", { name: /^Checks/ })).toBeNull();
  });

  it("is a setting with limits for repairs", async () => {
    const h = {
      settings: { default_provider: "lmstudio", terminal_mode: "advanced", verification_level: "balanced", repair_max_tries: 0 },
      projectPrompts: { project_rules: "", project_brief: "" },
      project: "/w/shop", provider: "lmstudio", models: [], modelsError: null, activeModelId: "m", rules: [],
      saveSettings: vi.fn(async () => {}), savePrompts: vi.fn(async () => {}), revokeRule: vi.fn(async () => {}),
      changeProvider: vi.fn(async () => {}), refreshModels: vi.fn(async () => {}),
    } as unknown as Harness;
    const updates: AppUpdates = {
      update: null, notice: null, install: null, inTheWay: null, stuck: false, dismiss: vi.fn(),
      read: vi.fn(async () => {}), check: vi.fn(), start: vi.fn(), cancel: vi.fn(), finish: vi.fn(),
    };
    render(
      <SettingsDialog h={h} updates={updates} section="general" onClose={vi.fn()} onEnginePage={vi.fn()} onVoiceModels={vi.fn()} />,
    );
    const levels = screen.getByRole("radiogroup", { name: "How carefully finished work is checked" });
    expect(within(levels).getByRole("radio", { name: "Balanced" })).toHaveAttribute("aria-checked", "true");
    expect(levels).toBeInTheDocument();
    fireEvent.click(within(levels).getByRole("radio", { name: "Auto" }));
    expect(screen.getByText(/With an online model, the app only suggests more/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Most tries for a task of a long job"), { target: { value: "4" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    // Exact calls do nothing with other programs and online models, and the page says so
    expect(screen.getByText(/With other programs and online models it changes nothing/)).toBeInTheDocument();
    await waitFor(() => expect(h.saveSettings).toHaveBeenCalledWith({ verification_level: "auto", repair_max_tries: 4 }));
  });

  it("tells how many tries a task of a long job has", () => {
    render(<TaskList tasks={[aTask("a", { status: "running", tries: 4 })]} mostTries={5} waitsForUser={false} />);
    expect(screen.getByText("Try 4 of 5")).toBeInTheDocument();
    let turn = newTurn(new AbortController(), [], 0);
    turn = applyTurnEvent(turn, { type: "job", data: aJob({ status: "running", most_tries: 2 }) }, 1);
    turn = applyTurnEvent(turn, { type: "job_task", data: { index: 1, count: 1, title: "Add", attempt: 1 } }, 2);
    turn = applyTurnEvent(turn, { type: "job_check", data: { good: false, for_user: "1 test fails.", attempt: 1 } }, 3);
    turn = applyTurnEvent(turn, { type: "job_task", data: { index: 1, count: 1, title: "Add", attempt: 2 } }, 4);
    expect(turn.timeline.at(-1)).toMatchObject({ text: "1 test fails. Try 2 of 2" });
  });
});
