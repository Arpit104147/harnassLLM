import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { PanelRight, RefreshCw, Search } from "lucide-react";
import type { EngineOverview, LibraryItem } from "../../api/client";
import type { Harness } from "../../state/useHarness";
import { EnginePage } from "./EnginePage";
import { FoldersPage } from "./FoldersPage";
import { LibraryTable } from "./LibraryTable";
import { choicesFor, LoadWindow } from "./load/LoadWindow";
import { ModelPanel, type PanelTab } from "./ModelPanel";
import { formatBytes } from "./parts";
import { SearchPage } from "./SearchPage";
import type { Downloads, ModelSearch } from "./useModelSearch";
import { type Official, useLibrary, useModelDraft } from "./useModels";
import { VoiceModelsPage } from "./VoiceModelsPage";

export type ModelsPage = "search" | "all" | LibraryItem["kind"] | "voice" | "engine" | "folders";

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
  onVoiceSettings,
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
  onVoiceSettings: () => void;
}) {
  const { library, engines, error, refresh } = useLibrary(h.client);
  const [selectedId, setSelectedId] = useState(wanted);
  const [tab, setTab] = useState<PanelTab>("load");
  // The model whose window to load it is open
  const [loadingId, setLoadingId] = useState<string | null>(null);
  // The panel that was closed last, to open it again
  const lastShown = useRef<string | null>(null);
  const [filter, setFilter] = useState("");

  const models = library?.models ?? [];
  const status = overview?.status ?? null;
  const selected = models.find((m) => m.id === selectedId) ?? null;
  const onSaved = useCallback(() => void refresh(), [refresh]);
  const draftState = useModelDraft(h.client, selected, { remember: true, onSaved });
  const { draft } = draftState;
  const downloaded = overview?.download.finished ?? 0;
  const downloading = overview?.download.running ?? false;
  const reloadOfficial = official.load;
  const tuningDone = overview?.tuning.best ?? null;

  useEffect(() => {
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
  const choices = choicesFor(selected?.id ?? "", models, engines?.engines ?? []);
  // The window reads what is saved, so that has to be done first
  const openWindow = (id: string) => void Promise.resolve(draft?.flush()).then(() => setLoadingId(id));
  const windowModel = models.find((m) => m.id === loadingId) ?? null;
  const closeWindow = () => {
    setLoadingId(null);
    reload();
    void refresh();
  };
  const actions = (m: LibraryItem) => {
    const chat = m.kind === "chat" && !m.problem;
    const copy = (text: string) => () => void navigator.clipboard?.writeText(text);
    return [
      chat && { label: "Use in new chat", run: () => onUse(m.id) },
      chat && { label: "Load model", run: () => openWindow(m.id) },
      { label: "Copy name", run: copy(m.id) },
      { label: "Copy file path", run: copy(m.path) },
      chat &&
        m.changed && {
          label: "Back to standard settings",
          run: () => {
            const { client } = h;
            if (!client) return;
            act(
              client
                .modelSettings(m.id)
                .then((found) => client.saveModelSettings(m.id, found.standard))
                .then(() => {
                  if (m.id === selectedId) reload();
                  return refresh();
                }),
            );
          },
        },
    ].filter((action) => action !== false);
  };
  // What changes the engines is followed by reading both lists again
  const changeEngines = (work: Promise<unknown> | undefined) =>
    act(work?.finally(() => Promise.all([refresh(), official.load()])));

  if (page === "search") {
    if (!h.client) return null;
    return <SearchPage client={h.client} search={search} downloads={downloads} downloadsButton={downloadsButton} />;
  }
  if (page === "voice") {
    return (
      <VoiceModelsPage
        client={h.client}
        programs={h.settings?.voice_programs ?? {}}
        onSave={h.saveSettings}
        onSettings={onVoiceSettings}
      />
    );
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
        <button
          type="button"
          className="ghost-btn"
          aria-label="Model panel"
          title={selected ? "Hide the model panel" : "Show the model panel"}
          aria-pressed={Boolean(selected)}
          disabled={!selected && shown.length === 0}
          onClick={() => {
            if (selected) {
              lastShown.current = selected.id;
              setSelectedId(null);
            } else {
              setSelectedId(shown.find((m) => m.id === lastShown.current)?.id ?? shown[0].id);
            }
          }}
        >
          <PanelRight size={16} />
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
                  engines && choices.engines.length === 0
                    ? " There is also no engine yet, the program that runs models: get one under Engine."
                    : ""
                }`
              : filter
                ? "No model matches."
                : "You have no models of this kind."}
          </p>
        ) : (
          <LibraryTable
            models={shown}
            selectedId={selectedId}
            status={status}
            free={overview ? overview.system.memory_total - overview.system.memory_used : 0}
            onSelect={setSelectedId}
            onSettings={(id) => {
              setSelectedId(id);
              setTab("load");
            }}
            actions={actions}
          />
        )}
        {selected && (
          <ModelPanel
            key={selected.id}
            client={h.client}
            model={selected}
            draft={draft}
            error={draftState.error}
            status={status}
            tuning={overview?.tuning ?? null}
            tab={tab}
            engines={choices.engines}
            helpers={choices.helpers}
            onTab={setTab}
            onTune={() => act(draft?.flush().then(() => h.client!.startTuning(selected.id)))}
            onStopTuning={() => act(h.client?.stopTuning())}
            onLoad={() => openWindow(selected.id)}
            onUnload={() => act(h.client?.unloadEngine())}
            onUse={() => void Promise.resolve(draft?.flush()).then(() => onUse(selected.id))}
          />
        )}
      </div>
      {loadingId && h.client && (
        <LoadWindow
          client={h.client}
          modelId={loadingId}
          name={windowModel?.name ?? loadingId}
          known={windowModel}
          tuning={overview?.tuning.running}
          onClose={closeWindow}
          onLoaded={() => {
            closeWindow();
            onEngineChanged();
            void h.refreshModels();
          }}
        />
      )}
    </>
  );
}
