import { compressionWords } from "../utils/models";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type {
  DownloadOption,
  FoundModel,
  HarnassClient,
  HubSearch,
  ModelCard,
  ModelDetails,
  ModelDownload,
  ModelDownloads,
} from "../api/client";
import { DownloadsButton } from "../features/models/DownloadsButton";
import { FoldersPage } from "../features/models/FoldersPage";
import { ModelsNav } from "../features/models/ModelsNav";
import { SearchPage } from "../features/models/SearchPage";
import { formatAge, formatDuration } from "../features/models/parts";
import { useDownloads, useModelSearch } from "../features/models/useModelSearch";

const GB = 1e9;

function found(name: string, extra: Partial<FoundModel> = {}): FoundModel {
  return {
    repo: `maker/${name}-GGUF`, name, publisher: "maker", downloads: 1_204_331, likes: 913, updated_at: "2020-01-01T00:00:00Z",
    parameters: "9B", architecture: "llama", vision: true, tools: true, thinking: null, needs_account: false, about_bytes: 5 * GB,
    ...extra,
  };
}

function option(label: string, extra: Partial<DownloadOption> = {}): DownloadOption {
  return {
    id: `${label}.gguf`, label, kind: "model", files: [], vision: null, size_bytes: 5 * GB, fits: "now", on_gpu: false,
    recommended: false, here: false, ...extra,
  };
}

const OPTIONS = [
  option("Q2_K"), option("Q3_K_M", { here: true }), option("Q4_K_S"),
  option("Q4_K_M", { recommended: true, on_gpu: true, vision: { path: "mmproj.gguf", size: GB, sha256: "" } }),
  option("Q5_K_M", { fits: "alone" }), option("Q6_K", { fits: "alone" }), option("Q8_0", { fits: "no" }),
  option("DFlash Q8_0", { kind: "helper", fits: "" }),
];

function download(extra: Partial<ModelDownload> = {}): ModelDownload {
  return {
    id: "d1", repo: "maker/Tiny-GGUF", revision: "a", option: "Q4_K_M.gguf", name: "Tiny", label: "Q4_K_M", folder: "/own", files: [],
    state: "running", note: "", error: "", size: 5 * GB, received: 2 * GB, speed: 20e6, seconds_left: 540, model_id: "", outdated: false,
    ...extra,
  };
}

const answer = (models: FoundModel[], extra: Partial<HubSearch> = {}): HubSearch => ({
  models, next: "", for_other_programs: 0, too_big: 0, limit_bytes: 18 * GB, ...extra,
});

function setup(open = true, items: ModelDownload[] = []) {
  const list = (next: ModelDownload[]): ModelDownloads => ({ items: next, folder: "/own", free_bytes: 26 * GB, reserve_bytes: 3 * GB });
  const client = {
    searchHub: vi.fn(async (_query: unknown, _cursor?: string) => answer([found("Tiny"), found("Other", { needs_account: true })])),
    hubModel: vi.fn(async (repo: string): Promise<ModelDetails> => ({
      ...found("Tiny"), repo, revision: "a", license: "apache-2.0", made_from: "lab/Tiny", context_length: 32768,
      page: `https://huggingface.co/${repo}`, options: OPTIONS,
    })),
    hubCard: vi.fn(async (): Promise<ModelCard> => ({
      summary: "Tiny is a model.", had_pictures: true,
      text: '## About\n\n<img src=x onerror="alert(1)">\n\n![chart](https://evil.example/x.png)\n\n[bad](javascript:alert(1))',
    })),
    modelDownloads: vi.fn(async () => list(items)),
    startModelDownload: vi.fn(async (_repo: string, _option: string) => list([download()])),
    pauseModelDownload: vi.fn(async () => list([download({ state: "paused" })])),
    continueModelDownload: vi.fn(async () => list([download()])),
    removeModelDownload: vi.fn(async () => list([])),
  };
  const onShow = vi.fn();
  function Host({ isOpen }: { isOpen: boolean }) {
    const api = client as unknown as HarnassClient;
    const search = useModelSearch(api, isOpen);
    const downloads = useDownloads(api);
    return (
      <>
        <ModelsNav page={isOpen ? "search" : "all"} search={search} onOpen={vi.fn()} />
        {isOpen && (
          <SearchPage
            client={api}
            search={search}
            downloads={downloads}
            downloadsButton={<DownloadsButton downloads={downloads} onShow={onShow} />}
          />
        )}
      </>
    );
  }
  const view = render(<Host isOpen={open} />);
  return { client, onShow, open: (isOpen: boolean) => view.rerender(<Host isOpen={isOpen} />) };
}
const box = () => screen.getByRole("searchbox", { name: "Search models by name or author" });
const asked = (client: ReturnType<typeof setup>["client"]) => client.searchHub.mock.calls.map(([query]) => query);

beforeEach(() => vi.useRealTimers());

describe("searching", () => {
  it("asks nothing before the page is open, and not again when it is opened once more", async () => {
    const { client, open } = setup(false);
    await act(async () => {});
    expect(client.searchHub).not.toHaveBeenCalled();
    open(true);
    await screen.findByRole("button", { name: /^Tiny/ });
    expect(asked(client)).toEqual([{ words: "", sort: "best", fits: true }]);
    expect(screen.getByText("Up to about 18.0 GB right now")).toBeInTheDocument();
    open(false);
    open(true);
    await act(async () => {});
    expect(client.searchHub).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: /^Tiny/ })).toBeInTheDocument();
  });

  it("waits until typing stops, and follows the filters at once", async () => {
    const { client } = setup();
    await screen.findByRole("button", { name: /^Tiny/ });
    vi.useFakeTimers();
    for (const words of ["q", "qw", "qwen"]) {
      fireEvent.change(box(), { target: { value: words } });
      await act(() => vi.advanceTimersByTimeAsync(200));
    }
    expect(client.searchHub).toHaveBeenCalledTimes(1);
    await act(() => vi.advanceTimersByTimeAsync(500));
    fireEvent.click(screen.getByRole("radio", { name: "Most likes" }));
    await act(() => vi.advanceTimersByTimeAsync(0));
    fireEvent.click(screen.getByRole("checkbox", { name: /Fits on this computer/ }));
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(asked(client).slice(1)).toEqual([
      { words: "qwen", sort: "best", fits: true },
      { words: "qwen", sort: "likes", fits: true },
      { words: "qwen", sort: "likes", fits: false },
    ]);
    expect(screen.getByRole("status")).toHaveTextContent("Results for “qwen”");
  });

  it("says what is hidden, loads more, and explains a problem", async () => {
    const { client } = setup();
    client.searchHub.mockResolvedValueOnce(answer([found("Tiny")], { next: "c2", too_big: 3, for_other_programs: 2 }));
    await screen.findByText(/3 models are hidden/);
    expect(screen.getByText(/2 models left out/)).toBeInTheDocument();
    client.searchHub.mockResolvedValueOnce(answer([found("Tiny"), found("Second")], { too_big: 1 }));
    fireEvent.click(screen.getByRole("button", { name: "Show more" }));
    await screen.findByText(/4 models are hidden/);
    expect(client.searchHub.mock.lastCall?.[1]).toBe("c2");
    expect(within(screen.getByRole("list", { name: "Models" })).getAllByRole("listitem")).toHaveLength(2);

    client.searchHub.mockRejectedValueOnce(new Error("Hugging Face cannot be reached."));
    fireEvent.click(screen.getByRole("button", { name: "Show all sizes" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("cannot be reached");
    client.searchHub.mockResolvedValueOnce(answer([]));
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("No model found.")).toBeInTheDocument();
  });

  it("goes through the results with the arrow keys", async () => {
    setup();
    const first = await screen.findByRole("button", { name: /^Tiny/ });
    box().focus();
    fireEvent.keyDown(box(), { key: "ArrowDown" });
    expect(first).toHaveFocus();
    fireEvent.keyDown(first, { key: "ArrowDown" });
    expect(screen.getByRole("button", { name: /^Other/ })).toHaveFocus();
    fireEvent.keyDown(document.activeElement!, { key: "ArrowDown" }); // the last one stays
    expect(screen.getByRole("button", { name: /^Other/ })).toHaveFocus();
    fireEvent.keyDown(document.activeElement!, { key: "ArrowUp" });
    fireEvent.keyDown(document.activeElement!, { key: "ArrowUp" });
    expect(box()).toHaveFocus();
  });
});

describe("one model", () => {
  it("shows the recommended version among its neighbours, and all on request", async () => {
    setup();
    const versions = await screen.findByRole("region", { name: "Versions to download" });
    await within(versions).findByText("Q4_K_M");
    const names = () => within(versions).getAllByRole("listitem").map((r) => r.querySelector(".option-name .mono")?.textContent);
    expect(names().slice(0, 5)).toEqual(["Q3_K_M", "Q4_K_S", "Q4_K_M", "Q5_K_M", "Q6_K"].slice(0, 5));
    const best = within(versions).getByText("Q4_K_M").closest("li")!;
    expect(within(best).getByText("Recommended")).toBeInTheDocument();
    expect(within(best).getByRole("img", { name: "With its file for pictures" })).toBeInTheDocument();
    expect(within(best).getByRole("img", { name: "Fits into the graphics memory" })).toBeInTheDocument();
    expect(within(within(versions).getByText("Q3_K_M").closest("li")!).getByText("On this computer")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show all 7 versions" }));
    expect(names().slice(0, 7)).toEqual(OPTIONS.slice(0, 7).map((o) => o.label));
    expect(screen.getByText("Larger than the memory")).toBeInTheDocument();
    expect(screen.getByText("1 helper file")).toBeInTheDocument();
    expect(screen.getByText(/About 26.0 GB are free on your disk/)).toBeInTheDocument();
  });

  it("starts a download, or says why it cannot", async () => {
    const { client } = setup();
    client.startModelDownload.mockRejectedValueOnce(new Error("This needs 5.0 GB, but only 4.0 GB are free."));
    const start = await screen.findByRole("button", { name: "Download Q4_K_M, 5.0 GB" });
    fireEvent.click(start);
    expect(await screen.findByRole("alert")).toHaveTextContent("only 4.0 GB are free");
    const after = await client.pauseModelDownload();
    client.modelDownloads.mockResolvedValue({ ...after, items: [download()] }); // the server remembers it
    fireEvent.click(start);
    expect(await screen.findByText("40%", { selector: ".option-progress" })).toBeInTheDocument();
    expect(client.startModelDownload).toHaveBeenLastCalledWith("maker/Tiny-GGUF", "Q4_K_M.gguf");
    expect(screen.queryByRole("button", { name: "Download Q4_K_M, 5.0 GB" })).toBeNull();
  });

  it("offers the web page when the maker wants an account", async () => {
    const { client } = setup();
    fireEvent.click(await screen.findByRole("button", { name: /^Other/ }));
    expect(await screen.findByText(/sign in on Hugging Face and accept their terms/)).toBeInTheDocument();
    await screen.findByText("Q4_K_M");
    expect(screen.queryByRole("button", { name: /^Download Q/ })).toBeNull();
    expect(screen.getByRole("link", { name: "Web page" })).toHaveAttribute("href", "https://huggingface.co/maker/Other-GGUF");
    expect(client.hubCard).toHaveBeenCalledTimes(1); // only for the first model
  });

  it("never runs or loads anything from a description", async () => {
    setup();
    const card = await screen.findByRole("region", { name: "Description" });
    await within(card).findByRole("heading", { name: "About" });
    expect(card.querySelector("img, script, iframe")).toBeNull();
    expect(within(card).getByText("bad").closest("a")?.getAttribute("href") ?? "").not.toContain("javascript");
    expect(within(card).getByText(/not by this app. Pictures are left out/)).toBeInTheDocument();
  });
});

describe("downloads", () => {
  it("shows how far it is, and can be paused, continued and cancelled", async () => {
    const { client } = setup(true, [download()]);
    fireEvent.click(await screen.findByRole("button", { name: "Downloads: 40%" }));
    expect(screen.getByRole("progressbar", { name: "Download of Tiny Q4_K_M" })).toHaveAttribute("aria-valuenow", "40");
    expect(screen.getByText("2.0 GB of 5.0 GB · 20 MB/s · about 9 min left")).toBeInTheDocument();
    client.modelDownloads.mockImplementation(client.pauseModelDownload);
    fireEvent.click(screen.getByRole("button", { name: "Pause: Tiny Q4_K_M" }));
    const goOn = await screen.findByRole("button", { name: "Continue: Tiny Q4_K_M" });
    goOn.focus();
    client.modelDownloads.mockImplementation(client.continueModelDownload);
    fireEvent.click(goOn);
    expect(await screen.findByRole("button", { name: "Pause: Tiny Q4_K_M" })).toHaveFocus(); // not lost
    await waitFor(() => expect(client.continueModelDownload).toHaveBeenCalledWith("d1"));
    client.modelDownloads.mockImplementation(client.removeModelDownload);
    fireEvent.click(screen.getByRole("button", { name: "Delete the download of Tiny Q4_K_M" }));
    expect(client.removeModelDownload).not.toHaveBeenCalledWith("d1"); // it asks first
    fireEvent.click(screen.getByRole("button", { name: "Confirm delete the download of Tiny Q4_K_M" }));
    expect(await screen.findByText("Nothing is being downloaded.")).toBeInTheDocument();
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(screen.queryByText("Nothing is being downloaded.")).toBeNull();
    expect(screen.getByRole("button", { name: "Downloads" })).toHaveFocus();
  });

  it("explains a failed one, and opens a finished one in the library", async () => {
    const { client, onShow } = setup(true, [
      download({ id: "a", state: "failed", error: "The connection was lost." }),
      download({ id: "b", name: "Ready", state: "done", model_id: "maker/ready" }),
    ]);
    fireEvent.click(await screen.findByRole("button", { name: "Downloads: Stopped" }));
    expect(screen.getByRole("alert")).toHaveTextContent("The connection was lost.");
    client.continueModelDownload.mockRejectedValueOnce(new Error("Still no internet."));
    fireEvent.click(screen.getByRole("button", { name: "Try again: Tiny Q4_K_M" }));
    expect(await screen.findByText("Still no internet.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show in library" }));
    expect(onShow).toHaveBeenCalledWith("maker/ready");
  });

  it("can go to another folder", async () => {
    const onChangeDownloads = vi.fn(async (_folder: string) => {});
    render(
      <FoldersPage
        folders={["/m"]} downloadFolder="/own" ownFolder={false} count={1} onChange={vi.fn(async () => {})}
        onChangeDownloads={onChangeDownloads} onRefresh={vi.fn(async () => {})}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Change" }));
    onChangeDownloads.mockRejectedValueOnce(new Error("The app may not write into this folder."));
    fireEvent.change(screen.getByRole("textbox", { name: "Folder for downloads" }), { target: { value: "/other" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("may not write");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.queryByRole("textbox", { name: "Folder for downloads" })).toBeNull());
    expect(onChangeDownloads).toHaveBeenLastCalledWith("/other");
    fireEvent.click(screen.getByRole("button", { name: "Use the app's own folder" }));
    expect(onChangeDownloads).toHaveBeenLastCalledWith("");
  });
});

it("writes ages and times in plain words", () => {
  const now = Date.parse("2026-12-23T12:00:00Z");
  const ages = ["2026-12-23T11:50:00Z", "2026-12-23T07:00:00Z", "2026-12-20T07:00:00Z", "2026-10-01T00:00:00Z", "2024-01-01T00:00:00Z", "?"];
  expect(ages.map((a) => formatAge(a, now))).toEqual(["this hour", "5 hours ago", "3 days ago", "2 months ago", "2 years ago", ""]);
  expect([0.2, 45, 540, 9000].map(formatDuration)).toEqual(["1 s", "45 s", "9 min", "2.5 h"]);
});

describe("plain words for versions", () => {
  it("says how strongly a version is compressed", () => {
    const names = ["IQ2_XXS", "Q3_K_M", "UD-Q4_K_XL", "Q5_K_M", "Q6_K", "Q8_0", "BF16", "mmproj"];
    expect(names.map(compressionWords)).toEqual([
      "smallest", "small", "balanced", "better quality", "better quality",
      "nearly the original", "original quality", "",
    ]);
  });
});
