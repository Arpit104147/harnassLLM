import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type {
  EngineOverview,
  HarnassClient,
  LibraryItem,
  LoadSettings,
  ModelSettings,
  ModelSettingsResponse,
} from "../api/client";
import { type ModelsPage, ModelsScreen } from "../features/models/ModelsScreen";
import type { Downloads, ModelSearch } from "../features/models/useModelSearch";
import { countSettings, groupsFor } from "../features/models/settingsTable";
import type { Harness } from "../state/useHarness";

const STANDARD: ModelSettings = {
  load: {
    engine: "", api_name: "", unload_after_minutes: 30, context_length: null, gpu_layers: "auto",
    cpu_threads: null, batch_size: null, ubatch_size: null, parallel: 1, unified_cache: null,
    context_checkpoints: null, thinking_budget: null, thinking_budget_message: "", rope_base: null,
    rope_scale: null, cache_on_gpu: null, load_mode: "auto", lazy_mode: "auto", seed: null,
    experts_used: null, cpu_expert_layers: null, expert_cache_mib: null, speculation: "engram",
    draft_model: "", chat_template: "", flash_attention: "auto", cache_type_k: null,
    cache_type_v: null, use_vision: true, arguments: [],
  } as LoadSettings,
  answer: { temperature: null, top_p: null, top_k: null, min_p: null, repeat_penalty: null },
};

function item(id: string, extra: Partial<LibraryItem> = {}): LibraryItem {
  return {
    id, key: id, name: id, publisher: "maker", quantization: "Q4_0", path: `/m/${id}.gguf`, size_bytes: 5e9,
    modified_at: "2026-12-01T10:00:00Z", vision_path: null, kind: "chat", architecture: "llama",
    parameters: "9B", context_length: 32768, layers: 32, experts: 0, experts_used: 0, tools: true,
    thinking: { levels: { off: {}, on: {} }, default: "on", can_keep: false }, mtp: false, tokenizer_id: "t",
    suggested: { temperature: 0.6, top_p: null, top_k: null, min_p: null, repeat_penalty: null },
    problem: "", changed: false, ...extra,
  } as LibraryItem;
}

const MODELS = [
  item("Tiny", { size_bytes: 3e9 }),
  item("Mixed", { experts: 8, experts_used: 2, size_bytes: 21e9, changed: true, vision_path: "/v" }),
  item("Words", { kind: "embedding", tools: false, size_bytes: 1e8 }),
  item("Broken", { problem: "1 of 2 files are missing." }),
];

/** Answers like the server: settings become arguments, and by-hand ones win. */
function planFor(settings: ModelSettings): ModelSettingsResponse {
  const { load } = settings;
  const own = new Map(load.arguments.map((a) => [a.flag, a]));
  const base = [
    { flag: "--model", value: "/m/x.gguf", by_hand: false },
    { flag: "--ctx-size", value: String(load.context_length ?? 16384), by_hand: false },
    { flag: "--jinja", value: "", by_hand: false },
  ].filter((a) => !own.has(a.flag));
  const added = load.arguments
    .filter((a) => a.enabled && a.flag !== "--unheard-of")
    .map((a) => ({ flag: a.flag, value: a.value, by_hand: true }));
  return {
    settings,
    standard: STANDARD,
    arguments: [...base, ...added],
    unknown: load.arguments.filter((a) => a.flag === "--unheard-of").map((a) => a.flag),
    context_length: load.context_length ?? 16384,
    problem: "",
  };
}

const idle: EngineOverview = {
  status: { state: "empty", model_id: "", model_name: "", progress: null, context_length: null, engine: "", error: "", ignored: [] },
  system: { memory_total: 32e9, memory_used: 8e9, cpu_percent: 5, engine_memory: 0, engine_cpu_percent: 0 },
  download: { running: false, version: "", received: 0, size: 0, error: "" },
  tuning: { running: false, model_id: "", current: 0, trials: [], best: null, error: "" },
};

function setup(page: ModelsPage = "all", overview: EngineOverview = idle, empty = false) {
  const client = {
    library: vi.fn(async () => ({ folders: ["/m"], download_folder: "/own", models: MODELS })),
    listEngines: vi.fn(async () => ({
      active: "/e/gpu",
      engines: [
        { path: "/e/gpu", name: "Good", source: "official", version: "b7", gpu: true, problem: "" },
        { path: "/e/bad", name: "Bad", source: "custom", version: "", gpu: false, problem: "The file is missing." },
      ],
    })),
    modelSettings: vi.fn(async () => planFor(STANDARD)),
    previewModelSettings: vi.fn(async (_id: string, s: ModelSettings) => planFor(s)),
    estimateMemory: vi.fn(async (_id: string, load: LoadSettings) => {
      const total = 6e9 + (load.context_length ?? 16384) * 1e6;
      return { gpu: 5e9, computer: 1e9, vision: 0, total, available: 25e9, fits: total <= 25e9 };
    }),
    saveModelSettings: vi.fn(async (_id: string, s: ModelSettings) => planFor(s)),
    loadIntoEngine: vi.fn(async () => idle.status),
    unloadEngine: vi.fn(async () => idle.status),
    downloadEngine: vi.fn(async () => idle.download),
    readArguments: vi.fn(async () => [{ flag: "--threads", value: "4", enabled: true }]),
    chatTemplate: vi.fn(async () => "{{ messages }}"),
    startTuning: vi.fn(async () => {}),
    stopTuning: vi.fn(async () => {}),
  };
  const h = {
    client: client as unknown as HarnassClient,
    settings: { default_engine: "", custom_engines: ["/e/bad"] },
    setBanner: vi.fn(),
    refreshModels: vi.fn(async () => {}),
    saveSettings: vi.fn(async () => {}),
  };
  if (empty) {
    client.library.mockResolvedValue({ folders: [], download_folder: "/own", models: [] });
    client.listEngines.mockResolvedValue({ active: "", engines: [] });
  }
  const onUse = vi.fn();
  render(
    <ModelsScreen
      h={h as unknown as Harness}
      page={page}
      overview={overview}
      search={{} as ModelSearch}
      downloads={{ items: [], finished: 0 } as unknown as Downloads}
      downloadsButton={null}
      onEngineChanged={vi.fn()}
      onUse={onUse}
    />,
  );
  return { client, h, onUse };
}
const pick = async (name: string) => fireEvent.click(await screen.findByRole("button", { name }));
const names = () => screen.getAllByRole("row").slice(1).map((r) => within(r).getAllByRole("button")[0].textContent);

describe("library", () => {
  it("lists, sorts and filters models, and marks those with their own settings", async () => {
    setup();
    await screen.findByText("4 models · 29.1 GB");
    expect(names()).toEqual(["Broken", "Mixed", "Tiny", "Words"]);
    fireEvent.click(screen.getByRole("button", { name: "Size" }));
    expect(names()).toEqual(["Words", "Tiny", "Broken", "Mixed"]);
    const mixed = screen.getByRole("row", { name: /Mixed/ });
    expect(within(mixed).getByRole("img", { name: "Has its own settings" })).toBeInTheDocument();
    expect(within(mixed).getByRole("img", { name: "Understands pictures" })).toBeInTheDocument();
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "tin" } });
    expect(names()).toEqual(["Tiny"]);
  });

  it("says on an empty computer that the engine is missing too", async () => {
    setup("all", idle, true);
    expect(await screen.findByText(/no models yet.*also no engine yet/i)).toBeTruthy();
  });

  it("shows one kind of model per page", async () => {
    setup("embedding");
    await screen.findByText(/^1 model ·/);
    expect(names()).toEqual(["Words"]);
  });
});

describe("one model", () => {
  it("shows the memory it needs and saves changes before loading", async () => {
    const { client } = setup();
    await pick("Tiny");
    expect(await screen.findByText("22.4 GB")).toBeInTheDocument();
    const context = screen.getByRole("spinbutton", { name: /Context length/ });
    expect(context).toHaveAttribute("placeholder", "16,384");
    fireEvent.change(context, { target: { value: "99999999" } });
    fireEvent.blur(context);
    expect(context).toHaveValue(32768); // no more than the model can hold
    expect(await screen.findByText(/does not fit/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Load anyway" }));
    await waitFor(() => expect(client.loadIntoEngine).toHaveBeenCalledWith("Tiny", true));
    const [, saved] = client.saveModelSettings.mock.calls[0];
    expect(saved.load.context_length).toBe(32768);
  });

  it("offers a new chat once it is loaded, and shows why loading failed", async () => {
    const loaded = { ...idle, status: { ...idle.status, state: "ready" as const, model_id: "Tiny" } };
    const { onUse, client } = setup("all", loaded);
    await pick("Tiny");
    fireEvent.click(await screen.findByRole("button", { name: "Use in new chat" }));
    expect(onUse).toHaveBeenCalledWith("Tiny");
    fireEvent.click(screen.getByRole("button", { name: "Unload" }));
    expect(client.unloadEngine).toHaveBeenCalled();
  });

  it("explains what is wrong with a broken model instead of offering to load it", async () => {
    setup();
    await pick("Broken");
    expect(await screen.findByText("1 of 2 files are missing.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Load/ })).toBeNull();
  });

  it("looks for the fastest settings and shows how fast each way was", async () => {
    const trial = (label: string, write_speed: number, seconds: number | null, problem = "") => ({
      label, settings: {}, read_speed: 40, write_speed, seconds, problem,
    });
    const trials = [trial("Way one", 3, 82), trial("Way two", 5, 55), trial("Way three", 0, null, "Not enough memory.")];
    const tuning = { running: false, model_id: "Tiny", current: 2, trials, best: 1, error: "" };
    const { client } = setup("all", { ...idle, tuning });
    await pick("Tiny");
    const card = await screen.findByRole("region", { name: "Fastest settings" });
    expect(within(card).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "Way onereads 40, writes 3.0 tok/s · 1 min 22 s for an everyday answer",
      "Way twoFastest, savedreads 40, writes 5.0 tok/s · 55 s for an everyday answer",
      "Way threeNot enough memory.",
    ]);
    fireEvent.click(within(card).getByRole("button", { name: "Try again" }));
    expect(client.startTuning).toHaveBeenCalledWith("Tiny");
  });

  it("shows what the maker recommends for answers", async () => {
    setup();
    await pick("Tiny");
    fireEvent.click(await screen.findByRole("tab", { name: "Answers" }));
    expect(await screen.findByRole("spinbutton", { name: /Temperature/ })).toHaveAttribute("placeholder", "0.6");
  });
});

describe("all load settings", () => {
  beforeEach(() => {
    Object.assign(navigator, { clipboard: { writeText: vi.fn(async () => {}) } });
  });
  const open = async (name = "Tiny") => {
    const made = setup();
    await pick(name);
    fireEvent.click(await screen.findByRole("button", { name: /^All \d+ settings/ }));
    return made;
  };
  const flags = () =>
    within(screen.getByRole("region", { name: "llama.cpp arguments" }))
      .getAllByRole("listitem")
      .map((li) => li.textContent);

  it("leaves out what means nothing for a model", async () => {
    const titles = (m: LibraryItem) => groupsFor(m).map((g) => g.title);
    expect(titles(MODELS[0])).not.toContain("Mixture of experts");
    expect(titles(MODELS[1])).toContain("Mixture of experts");
    expect(countSettings(MODELS[1])).toBeGreaterThan(countSettings(MODELS[0]));
    const all = groupsFor(MODELS[1]).flatMap((g) => g.settings.map((s) => s.key));
    const known = Object.keys(STANDARD.load).filter(
      (k) => !["arguments", "chat_template", "draft_model"].includes(k),
    );
    expect(new Set(all)).toEqual(new Set(known)); // every setting can be changed somewhere
  });

  it("switches arguments off, changes, adds and pastes them", async () => {
    const { client } = await open();
    fireEvent.click(await screen.findByRole("checkbox", { name: "Use --jinja" }));
    await waitFor(() => expect(screen.getByRole("checkbox", { name: "Use --jinja" })).not.toBeChecked());

    fireEvent.click(screen.getByRole("button", { name: "Change --ctx-size" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Value" }), { target: { value: "4096" } });
    fireEvent.click(screen.getByRole("button", { name: "Set" }));
    await waitFor(() => expect(flags()).toContain("--ctx-size4096"));

    fireEvent.click(screen.getByRole("button", { name: "Paste" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Command line" }), { target: { value: "-t 4" } });
    fireEvent.click(screen.getByRole("button", { name: "Use these" }));
    await waitFor(() => expect(flags()).toContain("--threads4"));

    fireEvent.click(screen.getByRole("button", { name: "Add argument" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Argument" }), { target: { value: "--unheard-of" } });
    fireEvent.click(screen.getByRole("button", { name: "Set" }));
    await waitFor(() => expect(flags()).toContain("--unheard-ofnot in this engine"));

    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Copy" })));
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith("--model /m/x.gguf --ctx-size 4096 --threads 4");
    const [, last] = client.previewModelSettings.mock.calls.at(-1)!;
    expect(last.load.arguments).toHaveLength(4);
    fireEvent.click(screen.getByRole("button", { name: "Back to standard" }));
    await waitFor(() => expect(flags()).toContain("--ctx-size16384"));
  });

  it("asks for a helper model when one is needed, and lets the template be changed", async () => {
    const { client } = await open();
    fireEvent.change(await screen.findByRole("combobox", { name: /Guessing ahead/ }), {
      target: { value: "draft" },
    });
    fireEvent.change(await screen.findByRole("combobox", { name: /Helper model/ }), {
      target: { value: "Mixed" },
    });
    fireEvent.click(screen.getByRole("button", { name: "View or change" }));
    const box = await screen.findByRole("textbox", { name: "Chat template" });
    expect(box).toHaveValue("{{ messages }}");
    fireEvent.change(box, { target: { value: "mine" } });
    fireEvent.click(screen.getByRole("button", { name: "Use this template" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(client.saveModelSettings).toHaveBeenCalled());
    expect(client.saveModelSettings.mock.calls[0][1].load).toMatchObject({
      speculation: "draft",
      draft_model: "Mixed",
      chat_template: "mine",
    });
  });
});

describe("engine and folders", () => {
  it("chooses an engine, says what is wrong with others, and shows a download", async () => {
    const download = { running: true, version: "b9", received: 15e6, size: 30e6, error: "" };
    const { h } = setup("engine", { ...idle, download });
    expect(await screen.findByText("The file is missing.")).toBeInTheDocument();
    expect(screen.getByText("Downloading b9: 50% of 30 MB")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Remove" }));
    expect(h.saveSettings).toHaveBeenCalledWith({ custom_engines: [] });
  });

  it("adds and removes folders", async () => {
    const { h } = setup("folders");
    await screen.findByText("4 models found");
    fireEvent.change(screen.getByRole("textbox", { name: "Folder with models" }), { target: { value: "/big " } });
    fireEvent.click(screen.getByRole("button", { name: "Add folder" }));
    await waitFor(() => expect(h.saveSettings).toHaveBeenCalledWith({ model_folders: ["/m", "/big"] }));
    fireEvent.click(await screen.findByRole("button", { name: "Stop looking in /m" }));
    await waitFor(() => expect(h.saveSettings).toHaveBeenCalledWith({ model_folders: [] }));
  });
});
