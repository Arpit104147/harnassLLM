import { type ReactNode, useEffect, useState } from "react";
import { RefreshCw, Search } from "lucide-react";
import type { EngineOverview, LibraryItem } from "../../api/client";
import type { Harness } from "../../state/useHarness";
import { EnginePage } from "./EnginePage";
import { FoldersPage } from "./FoldersPage";
import { LibraryTable } from "./LibraryTable";
import { LoadSettingsPage } from "./LoadSettingsPage";
import { ModelPanel } from "./ModelPanel";
import { formatBytes } from "./parts";
import { SearchPage } from "./SearchPage";
import type { Downloads, ModelSearch } from "./useModelSearch";
import { type Official, useLibrary, useModelDraft } from "./useModels";

export type ModelsPage = "search" | "all" | LibraryItem["kind"] | "engine" | "folders";

const TITLES: Partial<Record<ModelsPage, string>> = {
  all: "Library",
  chat: "Language models",
  embedding: "Text embedding",
  decision: "Decision models",
  drafter: "Helpers that guess ahead",
};

/** Models on disk, their settings, and the engine that runs them. */
export function ModelsScreen({
  h,
  page,
  overview,
  search,
  downloads,
  downloadsButton,
  official,
  wanted = null,
  onEngineChanged,
  onUse,
}: {
  h: Harness;
  page: ModelsPage;
  overview: EngineOverview | null;
  search: ModelSearch;
  downloads: Downloads;
  /** Shown at the top right */
  downloadsButton: ReactNode;
  /** The official engine builds */
  official: Official;
  /** A model to open right away, such as one that was just downloaded */
  wanted?: string | null;
  /** Ask for the state of the engine right away */
  onEngineChanged: () => void;
  onUse: (modelId: string) => void;
}) {
  const { library, engines, error, refresh } = useLibrary(h.client);
  const [selectedId, setSelectedId] = useState(wanted);
  const [allSettings, setAllSettings] = useState(false);
  const [filter, setFilter] = useState("");

  const models = library?.models ?? [];
  const status = overview?.status ?? null;
  const selected = models.find((m) => m.id === selectedId) ?? null;
  const draftState = useModelDraft(h.client, selected, () => void refresh());
  const { draft } = draftState;
  const downloaded = overview?.download.finished ?? 0;
  const downloading = overview?.download.running ?? false;
  const reloadOfficial = official.load;
  const tuningDone = overview?.tuning.best ?? null;

  useEffect(() => {
    setAllSettings(false);
    setFilter("");
  }, [page]);
  // A finished download is an engine the list does not have yet
  useEffect(() => {
    if (downloading) return;
    void refresh();
    if (downloaded) void reloadOfficial();
  }, [downloading, downloaded, refresh, reloadOfficial]);
  // A downloaded model is already in the library of the server
  const { finished } = downloads;
  useEffect(() => {
    if (finished) void refresh();
  }, [finished, refresh]);
  useEffect(() => {
    if (wanted) setSelectedId(wanted);
  }, [wanted]);
  // The fastest settings were saved by the server
  const { reload } = draftState;
  useEffect(() => {
    if (tuningDone === null) return;
    reload();
    void refresh();
  }, [tuningDone, reload, refresh]);

  const act = (work: Promise<unknown> | undefined) => {
    void work?.catch((err) => h.setBanner(err instanceof Error ? err.message : String(err))).finally(() => {
      onEngineChanged();
      void h.refreshModels();
    });
  };
  const load = async () => {
    if (!selected || !h.client) return;
    if (draft?.changed) await draft.save();
    await h.client.loadIntoEngine(selected.id, draft?.memory?.fits === false);
  };
  const engineChoices = (engines?.engines ?? [])
    .filter((e) => !e.problem)
    .map((e): [string, string] => [e.path, [e.name, e.release].filter(Boolean).join(" ")]);
  // What changes the engines is followed by reading both lists again
  const changeEngines = (work: Promise<unknown> | undefined) =>
    act(work?.finally(() => Promise.all([refresh(), official.load()])));

  if (page === "search") {
    if (!h.client) return null;
    return <SearchPage client={h.client} search={search} downloads={downloads} downloadsButton={downloadsButton} />;
  }
  if (page === "engine") {
    return (
      <EnginePage
        engines={engines}
        official={official.official}
        checking={official.checking}
        custom={h.settings?.custom_engines ?? []}
        autoUpdate={h.settings?.engine_auto_update ?? false}
        download={overview?.download ?? null}
        onChoose={(path) => changeEngines(h.saveSettings({ default_engine: path }))}
        onChangeCustom={(paths) => h.saveSettings({ custom_engines: paths }).then(() => refresh())}
        onDownload={(build) => act(h.client?.downloadEngine(build))}
        onBack={(build) => changeEngines(h.client?.goBackEngine(build))}
        onRemove={(build) => changeEngines(h.client?.removeEngine(build))}
        onCheck={() => void official.load(true)}
        onChannel={(channel) => changeEngines(h.saveSettings({ engine_channel: channel }))}
        onAutoUpdate={(on) => act(h.saveSettings({ engine_auto_update: on }))}
      />
    );
  }
  if (page === "folders") {
    return (
      <FoldersPage
        folders={library?.folders ?? []}
        downloadFolder={library?.download_folder ?? ""}
        ownFolder={!h.settings?.download_folder}
        onChangeDownloads={(folder) => h.saveSettings({ download_folder: folder }).then(() => refresh())}
        count={models.length}
        onChange={(folders) => h.saveSettings({ model_folders: folders }).then(() => refresh())}
        onRefresh={() => refresh(true)}
      />
    );
  }
  if (allSettings && draft && h.client) {
    const { client } = h;
    return (
      <LoadSettingsPage
        draft={draft}
        engines={engineChoices}
        helpers={models
          .filter((m) => m.id !== draft.model.id && (m.kind === "drafter" || m.kind === "chat") && !m.problem)
          .map((m) => [m.id, m.name])}
        loaded={status?.model_id === draft.model.id && status.state === "ready"}
        onBack={() => setAllSettings(false)}
        onLoad={() => act(load())}
        onReadArguments={(text) => client.readArguments(draft.model.id, text)}
        onReadTemplate={() => client.chatTemplate(draft.model.id)}
      />
    );
  }

  const words = filter.toLowerCase().split(/\s+/).filter(Boolean);
  const shown = models.filter(
    (m) =>
      (page === "all" || m.kind === page) &&
      words.every((w) => `${m.name} ${m.id} ${m.architecture} ${m.quantization}`.toLowerCase().includes(w)),
  );
  const size = shown.reduce((sum, m) => sum + m.size_bytes, 0);
  return (
    <>
      <header className="topbar">
        <h1>{TITLES[page]}</h1>
        <span className="muted">
          {library && `${shown.length === 1 ? "1 model" : `${shown.length} models`} · ${formatBytes(size)}`}
        </span>
        <span className="grow" />
        <label className="search-box">
          <Search size={14} />
          <input
            type="search"
            placeholder="Filter models"
            aria-label="Filter models"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
        </label>
        <button
          type="button"
          className="ghost-btn"
          aria-label="Look for new models"
          title="Look for new models"
          onClick={() => void refresh(true)}
        >
          <RefreshCw size={15} />
        </button>
        {downloads.items.length > 0 && downloadsButton}
      </header>
      {error && (
        <div className="banner" role="alert">
          <span>{error}</span>
        </div>
      )}
      <div className={`models-layout ${selected ? "with-panel" : ""}`}>
        {library && shown.length === 0 ? (
          <p className="models-empty">
            {models.length === 0
              ? `No models yet. Download one under Find models, or add a folder with GGUF files under Model folders.${
                  engines && engineChoices.length === 0
                    ? " There is also no engine yet, the program that runs models: get one under Engine."
                    : ""
                }`
              : filter
                ? "No model matches."
                : "You have no models of this kind."}
          </p>
        ) : (
          <LibraryTable models={shown} selectedId={selectedId} status={status} onSelect={setSelectedId} />
        )}
        {selected && (
          <ModelPanel
            key={selected.id}
            model={selected}
            draft={draft}
            status={status}
            tuning={overview?.tuning ?? null}
            engines={engineChoices}
            onAllSettings={() => setAllSettings(true)}
            onTune={() => act(h.client?.startTuning(selected.id))}
            onStopTuning={() => act(h.client?.stopTuning())}
            onLoad={() => act(load())}
            onUnload={() => act(h.client?.unloadEngine())}
            onUse={() => onUse(selected.id)}
            onClose={() => setSelectedId(null)}
          />
        )}
      </div>
    </>
  );
}
