import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { EngineOverview, EnginesResponse, HarnassClient, OfficialEngines, OfficialRow } from "../api/client";
import { ModelsNav } from "../features/models/ModelsNav";
import { ModelsScreen } from "../features/models/ModelsScreen";
import type { Downloads, ModelSearch } from "../features/models/useModelSearch";
import type { Harness } from "../state/useHarness";

const engine = (path: string, name: string, more: Partial<EnginesResponse["engines"][number]> = {}) => ({
  path,
  name,
  source: "official",
  version: "b8",
  kind: "vulkan",
  release: "b8",
  gpu: true,
  problem: "",
  ...more,
});

const ENGINES: EnginesResponse = {
  active: "/e/vulkan",
  chosen: "/e/vulkan",
  best: "/e/vulkan",
  engines: [
    engine("/e/vulkan", "llama.cpp Vulkan"),
    engine("/e/studio", "LM Studio, processor only", { source: "lmstudio", release: "2.89.0", kind: "cpu" }),
    engine("/e/bad", "bad", { source: "custom", release: "", problem: "The file is missing." }),
  ],
};

const row = (id: string, name: string, more: Partial<OfficialRow> = {}): OfficialRow => ({
  id,
  name,
  about: `About ${name}.`,
  size_bytes: 27e6,
  why_not: "",
  recommended: false,
  installed: "",
  previous: "",
  update: false,
  ...more,
});

const OFFICIAL: OfficialEngines = {
  hardware: "Intel Iris Xe, works with Vulkan",
  reason: "Recommended: Vulkan, which uses your graphics chip.",
  hint: "",
  channel: "stable",
  version: "1.2.0",
  build: "b9",
  date: "2026-12-20",
  checked: Date.now() / 1000 - 7200,
  problem: "",
  auto_problem: "",
  updates: true,
  builds: [
    row("cpu", "Processor only", { installed: "b9" }),
    row("vulkan", "Vulkan", { recommended: true, installed: "b8", previous: "b7", update: true }),
    row("cuda-13", "CUDA 13.5", { why_not: "Needs an NVIDIA graphics chip.", size_bytes: 640e6 }),
    row("rocm", "ROCm"),
  ],
};

const IDLE = { running: false, version: "", received: 0, size: 0, error: "", build: "", finished: 0 };

function setup({
  official = OFFICIAL as OfficialEngines | null,
  download = IDLE as EngineOverview["download"],
  engines = ENGINES,
} = {}) {
  const client = {
    library: vi.fn(async () => ({ folders: [], download_folder: "/own", models: [] })),
    listEngines: vi.fn(async () => engines),
    downloadEngine: vi.fn(async () => download),
    goBackEngine: vi.fn(async () => OFFICIAL),
    removeEngine: vi.fn(async () => OFFICIAL),
  };
  const h = {
    client: client as unknown as HarnassClient,
    settings: { default_engine: "", custom_engines: ["/e/bad"], engine_auto_update: false },
    setBanner: vi.fn(),
    refreshModels: vi.fn(async () => {}),
    saveSettings: vi.fn(async () => {}),
  };
  const load = vi.fn(async () => {});
  render(
    <ModelsScreen
      h={h as unknown as Harness}
      page="engine"
      overview={{ download, status: {}, tuning: {} } as unknown as EngineOverview}
      search={{} as ModelSearch}
      downloads={{ items: [], finished: 0 } as unknown as Downloads}
      downloadsButton={null}
      official={{ official, checking: false, load }}
      onEngineChanged={vi.fn()}
      onUse={vi.fn()}
      onVoiceSettings={vi.fn()}
    />,
  );
  return { client, h, load };
}

const rowNamed = (name: string) => screen.getByRole("listitem", { name });
const click = (name: string | RegExp, role = "button") => fireEvent.click(screen.getByRole(role, { name }));

describe("engine page", () => {
  it("shows this computer and the builds that fit it", async () => {
    setup();
    expect(screen.getByText("Intel Iris Xe, works with Vulkan")).toBeInTheDocument();
    expect(screen.getByText("Last checked 2 hours ago")).toBeInTheDocument();
    expect(within(rowNamed("Vulkan")).getByText("Recommended")).toBeInTheDocument();
    expect(within(rowNamed("Vulkan")).getByText("b9 is out, 27 MB.")).toBeInTheDocument();
    expect(within(rowNamed("Processor only")).getByText("Latest version")).toBeInTheDocument();
    expect(screen.queryByRole("listitem", { name: "CUDA 13.5" })).toBeNull();
    click("All", "radio");
    const cuda = rowNamed("CUDA 13.5");
    expect(within(cuda).getByText("Needs an NVIDIA graphics chip.")).toBeInTheDocument();
    expect(within(cuda).queryByRole("button")).toBeNull();
  });

  it("downloads, updates, goes back and removes", async () => {
    const { client, load } = setup();
    click("Download 27 MB, ROCm");
    expect(client.downloadEngine).toHaveBeenCalledWith("rocm");
    click("Update Vulkan to b9");
    expect(client.downloadEngine).toHaveBeenCalledWith("vulkan");
    click("More for Vulkan");
    click("Go back to b7", "menuitem");
    expect(client.goBackEngine).toHaveBeenCalledWith("vulkan");
    click("More for Processor only");
    expect(screen.queryByRole("menuitem", { name: /Go back/ })).toBeNull();
    click("Remove", "menuitem");
    expect(client.removeEngine).toHaveBeenCalledWith("cpu");
    await waitFor(() => expect(load).toHaveBeenCalled());
  });

  it("chooses the engine in use in a menu that works with the keyboard", async () => {
    const { h } = setup();
    fireEvent.click(await screen.findByRole("button", { name: "Engine in use: llama.cpp Vulkan b8" }));
    const items = screen.getAllByRole("menuitemradio");
    expect(items.map((i) => i.getAttribute("aria-checked"))).toEqual(["false", "true", "false", "false"]);
    expect(items[1]).toHaveFocus();
    fireEvent.keyDown(items[1], { key: "ArrowDown" });
    expect(items[2]).toHaveFocus();
    expect(items[3]).toHaveAttribute("aria-disabled", "true");
    expect(items[3]).toHaveTextContent("The file is missing.");
    fireEvent.click(items[3]);
    expect(h.saveSettings).not.toHaveBeenCalled();
    fireEvent.click(items[0]);
    expect(h.saveSettings).toHaveBeenCalledWith({ default_engine: "" });
  });

  it("checks for updates, and keeps the channel and updating by itself", async () => {
    const { h, load } = setup();
    click("Check for updates");
    expect(load).toHaveBeenCalledWith(true);
    click("Newest build", "radio");
    expect(h.saveSettings).toHaveBeenCalledWith({ engine_channel: "nightly" });
    click("Update by itself", "switch");
    expect(h.saveSettings).toHaveBeenCalledWith({ engine_auto_update: true });
    click("Remove /e/bad");
    expect(h.saveSettings).toHaveBeenCalledWith({ custom_engines: [] });
  });

  it("shows a download in its row, and what went wrong", () => {
    setup({ download: { ...IDLE, running: true, build: "rocm", received: 15e6, size: 30e6 } });
    expect(screen.getByRole("progressbar", { name: "Downloading ROCm" })).toHaveAttribute("aria-valuenow", "50");
    expect(screen.getByRole("button", { name: "Update Vulkan to b9" })).toBeDisabled();
  });

  it("says why a download failed", () => {
    setup({ download: { ...IDLE, build: "rocm", error: "The download is damaged." } });
    expect(within(rowNamed("ROCm")).getByRole("alert")).toHaveTextContent("The download is damaged.");
  });

  it("works without internet, and says why updating by itself failed", () => {
    setup({
      official: {
        ...OFFICIAL,
        checked: 0,
        build: "",
        version: "",
        problem: "GitHub cannot be reached.",
        auto_problem: "Updating by itself did not work.",
        builds: [row("vulkan", "Vulkan", { size_bytes: 0 })],
      },
    });
    expect(screen.getByText("Not checked yet")).toBeInTheDocument();
    expect(screen.getByText("GitHub cannot be reached.")).toBeInTheDocument();
    expect(screen.getByText("Updating by itself did not work.")).toBeInTheDocument();
    expect(within(rowNamed("Vulkan")).queryByRole("button")).toBeNull();
  });

  it("says on an empty computer that there is no engine", async () => {
    setup({ engines: { active: "", chosen: "", best: "", engines: [] } });
    expect(await screen.findByText(/no engine on this computer yet/)).toBeInTheDocument();
  });

  it("marks Engine in the menu when there is an update", () => {
    const { rerender } = render(<ModelsNav page="all" search={{} as ModelSearch} onOpen={vi.fn()} />);
    expect(screen.queryByRole("img", { name: "Update available" })).toBeNull();
    rerender(<ModelsNav page="all" search={{} as ModelSearch} engineUpdate onOpen={vi.fn()} />);
    expect(within(screen.getByRole("button", { name: /Engine/ })).getByRole("img")).toHaveAccessibleName(
      "Update available",
    );
  });
});
