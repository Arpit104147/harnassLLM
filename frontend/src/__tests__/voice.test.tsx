import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { HarnassClient } from "../api/client";
import type { VoiceModelRow, VoiceOverview } from "../api/v049";
import { VoiceModelsPage } from "../features/models/VoiceModelsPage";
import { editable } from "../features/settings/draft";
import { VoicePage } from "../features/settings/VoicePage";
import { toPcm } from "../features/voice/microphone";
import { ReadAloud, ReaderContext } from "../features/voice/ReadAloud";
import { useVoice, type VoiceState } from "../features/voice/useVoice";
import { VoiceBar } from "../features/voice/VoiceBar";
import type { Harness } from "../state/useHarness";

const row = (over: Partial<VoiceModelRow>): VoiceModelRow => ({
  id: "kokoro", engine: "audio.cpp", does: "speak", name: "Kokoro 82M", about: "Sounds natural.", languages: "English, Hindi and 7 more",
  size: 189_550_976, installed: false, chosen: false, engine_ready: false, missing: "", download: null,
  people: [
    { id: "af_heart", name: "Heart, woman", language: "English (US)", code: "en-us" },
    { id: "hf_alpha", name: "Alpha, woman", language: "Hindi", code: "hi" },
  ],
  ...over,
});
const build = { name: "Vulkan", about: "Uses the graphics chip.", size_bytes: 95_517_504, why_not: "", recommended: true, installed: "", previous: "", update: false };
const overview = (over: Partial<VoiceOverview> = {}): VoiceOverview => ({
  engines: [
    {
      name: "audio.cpp", does: "Speaks and listens", page: "", version: "v0.9.9", problem: "", checked: 1, own: "", own_problem: "",
      ready: false, update: false, builds: [{ id: "vulkan", ...build }],
    },
  ],
  getting: {},
  models: [row({}), row({ id: "whisper-base", engine: "whisper.cpp", does: "listen", name: "Whisper Base", size: 59_707_625, people: [] })],
  speaks: false, listens: false, speaking: false, records: "computer",
  ...over,
});
const clientWith = (voice: VoiceOverview) => ({
  voice: vi.fn(async () => voice),
  changeVoiceEngine: vi.fn(async () => voice),
  changeVoiceModel: vi.fn(async () => voice),
  tryVoice: vi.fn(async () => ({ text: "" })),
});

/** The app at the other end of the line. */
class FakeApp {
  sent: Record<string, unknown>[] = [];
  sounds = 0;
  requests = 0;
  closed = false;
  private out!: ReadableStreamDefaultController<Uint8Array>;
  readonly client = {
    openVoiceLine: async (signal: AbortSignal) => {
      signal.addEventListener("abort", () => (this.closed = true));
      return new ReadableStream<Uint8Array>({ start: (out) => void (this.out = out) });
    },
    tellVoice: async (_line: string, commands: Record<string, unknown>[]) => {
      this.requests += 1;
      this.sent.push(...commands);
      await new Promise((r) => setTimeout(r, 5));
      return { taken: commands.length };
    },
    soundForVoice: async (_line: string, pcm: ArrayBuffer) => void (this.sounds += pcm.byteLength),
  } as unknown as HarnassClient;
  /** An event arrives, cut in the middle as it can happen. */
  async say(event: object) {
    const bytes = new TextEncoder().encode(`\n${JSON.stringify(event)}\n`);
    await act(async () => {
      this.out.enqueue(bytes.slice(0, 9));
      this.out.enqueue(bytes.slice(9));
      await new Promise((r) => setTimeout(r, 25));
    });
  }
  async end() {
    await act(async () => {
      this.out.close();
      await new Promise((r) => setTimeout(r, 10));
    });
  }
}

describe("voice mode", () => {
  const start = async (go: (voice: VoiceState) => void, says: object) => {
    const app = new FakeApp();
    const onSaid = vi.fn();
    const onMissing = vi.fn();
    const hook = renderHook(() => useVoice({ client: app.client, onSaid, onMissing }));
    await act(async () => go(hook.result.current));
    await app.say({ type: "ready", id: "l1", speaks: true, listens: true, records: "computer", ...says });
    return { app, onSaid, onMissing, voice: () => hook.result.current };
  };
  const turnOn = (voice: VoiceState) => voice.toggle();

  it("listens, shows the words while they are spoken, and sends them after the pause", async () => {
    const { app, voice, onSaid } = await start(turnOn, {});
    expect(voice()).toMatchObject({ active: true, listens: true });
    expect(app.sent).toEqual([{ type: "listen", on: true }]);
    await app.say({ type: "heard", text: "What does", final: false });
    expect(voice().words).toBe("What does");
    expect(onSaid).not.toHaveBeenCalled();
    await app.say({ type: "heard", text: "What does this do?", final: true });
    expect(onSaid).toHaveBeenCalledWith("What does this do?");
    expect(voice().words).toBe("");
  });

  it("reads the answer out piece by piece, in order, and can be told to be quiet", async () => {
    const { app, voice } = await start(turnOn, { listens: false });
    expect(app.sent).toEqual([]); // nothing to listen with, so it only reads
    act(() => {
      for (const word of ["Hello ", "there. ", "How ", "are ", "you?"]) voice().answer(word, word === "Hello ");
      voice().endAnswer();
    });
    await waitFor(() => expect(app.sent).toHaveLength(6));
    expect(app.sent.map((s) => s.text ?? s.type).join("")).toBe("Hello there. How are you?answer_end");
    expect(app.requests).toBe(2); // the first word, and the rest together while that was on its way
    await app.say({ type: "speaking", text: "Hello there." });
    expect(voice()).toMatchObject({ speaking: true, words: "Hello there." });
    act(() => voice().quiet());
    await app.say({ type: "quiet" });
    expect(app.sent.at(-1)).toEqual({ type: "stop" });
    expect(voice()).toMatchObject({ speaking: false, active: true });
  });

  it("leads to the voices when there is none yet", async () => {
    const { app, voice, onMissing } = await start(turnOn, { speaks: false, listens: false });
    expect(onMissing).toHaveBeenCalledTimes(1);
    expect(voice().active).toBe(false);
    expect(app.closed).toBe(true);
  });

  it("reads an earlier answer out without voice mode, and hangs up afterwards", async () => {
    const { app, voice } = await start((now) => now.read("m7", "The **test** passes."), {});
    expect(app.sent).toEqual([{ type: "say", text: "The **test** passes." }]);
    expect(voice()).toMatchObject({ reading: "m7", active: false });
    await app.say({ type: "quiet" });
    expect(voice().reading).toBeNull();
    expect(app.closed).toBe(true);
  });

  it("ends when the app is gone, and says what does not work", async () => {
    const { app, voice } = await start(turnOn, {});
    await app.say({ type: "failed", message: "No microphone answers." });
    expect(voice()).toMatchObject({ active: true, problem: "No microphone answers." });
    await app.end();
    expect(voice().active).toBe(false);
  });
});

describe("the bar of voice mode", () => {
  const state = (over: Partial<VoiceState>): VoiceState => ({
    active: true, reading: null, speaking: false, listens: true, talking: false, words: "", level: 0, problem: "",
    toggle: vi.fn(), stop: vi.fn(), quiet: vi.fn(), read: vi.fn(), answer: vi.fn(), endAnswer: vi.fn(), notice: vi.fn(), ...over,
  });
  it("says what it does, and stops speaking or ends", () => {
    const voice = state({ speaking: true, words: "The test passes." });
    const { rerender } = render(<VoiceBar voice={voice} busy />);
    expect(screen.getByRole("status")).toHaveTextContent("Speaking");
    expect(screen.getByText("The test passes.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Stop speaking" }));
    expect(voice.quiet).toHaveBeenCalled();
    rerender(<VoiceBar voice={state({})} busy={false} />);
    expect(screen.getByRole("status")).toHaveTextContent("Listening");
    rerender(<VoiceBar voice={state({ listens: false })} busy={false} />);
    expect(screen.getByRole("status")).toHaveTextContent("Reads answers aloud");
    rerender(<VoiceBar voice={state({ problem: "No microphone answers." })} busy={false} />);
    expect(screen.getByRole("alert")).toHaveTextContent("No microphone answers.");
    rerender(<VoiceBar voice={state({ active: false })} busy={false} />);
    expect(screen.queryByRole("region")).toBeNull();
  });
  it("has a button at each answer that reads it out or stops", () => {
    const reader = { reading: null as string | null, read: vi.fn(), quiet: vi.fn() };
    const at = (reading: string | null) => (
      <ReaderContext.Provider value={{ ...reader, reading }}>
        <ReadAloud id="a1" text="Hello." />
      </ReaderContext.Provider>
    );
    const { rerender } = render(at(null));
    fireEvent.click(screen.getByRole("button", { name: "Read aloud" }));
    expect(reader.read).toHaveBeenCalledWith("a1", "Hello.");
    rerender(at("a1"));
    fireEvent.click(screen.getByRole("button", { name: "Stop reading" }));
    expect(reader.quiet).toHaveBeenCalled();
    rerender(at("another answer"));
    expect(screen.getByRole("button", { name: "Read aloud" })).toBeInTheDocument();
  });
});

describe("the voices under Models", () => {
  const show = (voice: VoiceOverview) => {
    const client = clientWith(voice);
    const onSave = vi.fn(async () => {});
    render(<VoiceModelsPage client={client as unknown as HarnassClient} programs={{}} onSave={onSave} onSettings={vi.fn()} />);
    return { client, onSave };
  };
  it("downloads a voice and an engine, each with its size", async () => {
    const { client } = show(overview());
    fireEvent.click(await screen.findByRole("button", { name: "Download 190 MB, Kokoro 82M" }));
    expect(client.changeVoiceModel).toHaveBeenCalledWith("kokoro", "get");
    fireEvent.click(screen.getByRole("button", { name: "Download 96 MB, Vulkan" }));
    expect(client.changeVoiceEngine).toHaveBeenCalledWith({ engine: "audio.cpp", kind: "vulkan", do: "get" });
    fireEvent.click(screen.getByRole("button", { name: "Check for updates" }));
    await waitFor(() => expect(client.voice).toHaveBeenCalledWith(true));
  });
  it("says what a voice still needs instead of offering it", async () => {
    show(overview({ models: [row({ missing: "Needs eSpeak NG, which is not on this computer." })] }));
    expect(await screen.findByText(/Needs eSpeak NG/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Kokoro/ })).toBeNull();
  });
  it("shows a download that runs, and asks before it deletes a model", async () => {
    const download = { id: "d", option: "whisper-base", state: "running", received: 30_000_000, size: 60_000_000, note: "", error: "" };
    const voice = overview({
      models: [
        row({ installed: true, chosen: true }),
        row({ id: "supertonic", name: "Supertonic 3", installed: true }),
        row({ id: "whisper-base", does: "listen", name: "Whisper Base", download: download as unknown as VoiceModelRow["download"] }),
      ],
    });
    const { client, onSave } = show(voice);
    expect(await screen.findByRole("progressbar", { name: "Downloading Whisper Base" })).toHaveAttribute("aria-valuenow", "50");
    fireEvent.click(screen.getByRole("button", { name: "Pause" }));
    expect(client.changeVoiceModel).toHaveBeenCalledWith("whisper-base", "pause");
    fireEvent.click(screen.getByRole("button", { name: "Use Supertonic 3" }));
    expect(onSave).toHaveBeenCalledWith({ voice_speaker: "supertonic", voice_person: "" });
    fireEvent.click(screen.getByRole("button", { name: "Delete Kokoro 82M" }));
    expect(client.changeVoiceModel).toHaveBeenCalledTimes(1);
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Delete" }));
    expect(client.changeVoiceModel).toHaveBeenLastCalledWith("kokoro", "delete");
  });
  it("updates an engine, and takes one that the user built", async () => {
    const voice = overview();
    Object.assign(voice.engines[0].builds[0], { installed: "v0.9.8", previous: "v0.9.7", update: true });
    const { client, onSave } = show(voice);
    fireEvent.click(await screen.findByRole("button", { name: "Update Vulkan to v0.9.9" }));
    expect(client.changeVoiceEngine).toHaveBeenCalledWith({ engine: "audio.cpp", kind: "vulkan", do: "get" });
    fireEvent.click(screen.getByRole("button", { name: "More for Vulkan" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Go back to v0.9.7" }));
    expect(client.changeVoiceEngine).toHaveBeenLastCalledWith({ engine: "audio.cpp", kind: "vulkan", do: "back" });
    fireEvent.change(screen.getByLabelText("Path of your own audiocpp_server"), { target: { value: "/home/me/audiocpp_server" } });
    fireEvent.click(screen.getByRole("button", { name: "Use this one" }));
    expect(onSave).toHaveBeenCalledWith({ voice_programs: { "audio.cpp": "/home/me/audiocpp_server" } });
  });
});

describe("the voice page in the settings", () => {
  const show = (voice: VoiceOverview) => {
    const client = clientWith(voice);
    const set = vi.fn();
    const onModels = vi.fn();
    const draft = editable({} as Parameters<typeof editable>[0]);
    render(<VoicePage h={{ client } as unknown as Harness} draft={draft} set={set} onModels={onModels} />);
    return { client, set, onModels };
  };
  it("sets reading aloud up with one button", async () => {
    const { client, onModels } = show(overview());
    fireEvent.click(await screen.findByRole("button", { name: "Set it up, 285 MB" }));
    expect(client.changeVoiceModel).toHaveBeenCalledWith("kokoro", "get");
    fireEvent.click(screen.getByRole("button", { name: "Get a model" }));
    expect(onModels).toHaveBeenCalled();
  });
  it("takes the next voice where the first one lacks something", async () => {
    const models = [row({ missing: "Needs eSpeak NG." }), row({ id: "supertonic", name: "Supertonic 3" })];
    const { client } = show(overview({ models }));
    expect(await screen.findByText(/the voice Supertonic 3/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^Set it up/ }));
    expect(client.changeVoiceModel).toHaveBeenCalledWith("supertonic", "get");
  });
  it("lets the user hear a voice before it is saved, and says what went wrong", async () => {
    const { client, set } = show(overview({ speaks: true, models: [row({ installed: true, engine_ready: true })] }));
    fireEvent.change(await screen.findByLabelText("Voice"), { target: { value: "hf_alpha" } });
    expect(set).toHaveBeenCalledWith({ voice_person: "hf_alpha" });
    client.tryVoice.mockRejectedValueOnce(new Error("The sound could not be played: no device"));
    fireEvent.click(screen.getByRole("button", { name: "Listen to it" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The sound could not be played");
    expect(client.tryVoice).toHaveBeenCalledWith({ speaker: "kokoro", person: "", speed: 1 });
  });
});

it("turns the sound of the window into 16,000 numbers a second", () => {
  const second = new Float32Array(48_000).fill(0.5);
  const pcm = new Int16Array(toPcm(second, 48_000));
  expect(pcm).toHaveLength(16_000);
  expect(pcm[100]).toBe(16383);
  expect(new Int16Array(toPcm(new Float32Array([2, -2]), 16_000))).toEqual(new Int16Array([32767, -32767]));
});
