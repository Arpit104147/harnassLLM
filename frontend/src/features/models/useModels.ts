import { useCallback, useEffect, useRef, useState } from "react";
import type {
  EngineOverview,
  EnginesResponse,
  HarnassClient,
  LibraryItem,
  LibraryResponse,
  MemoryEstimate,
  ModelSettings,
  ModelSettingsResponse,
  OfficialEngines,
} from "../../api/client";

const message = (err: unknown) => (err instanceof Error ? err.message : String(err));

/** Ask for the state of the engine: often while it loads, seldom while nothing happens. */
export function useEngineOverview(client: HarnassClient | null): [EngineOverview | null, () => void] {
  const [overview, setOverview] = useState<EngineOverview | null>(null);
  const [round, setRound] = useState(0);
  const busy =
    overview?.status.state === "loading" || Boolean(overview?.download.running || overview?.tuning.running);

  useEffect(() => {
    if (!client) return;
    let gone = false;
    let timer = 0;
    const ask = async () => {
      if (document.visibilityState !== "hidden") {
        const next = await client.engineOverview().catch(() => null);
        if (gone) return;
        if (next) setOverview(next);
      }
      timer = window.setTimeout(ask, busy ? 500 : 2500);
    };
    void ask();
    return () => {
      gone = true;
      window.clearTimeout(timer);
    };
  }, [client, busy, round]);

  return [overview, useCallback(() => setRound((n) => n + 1), [])];
}

/** The models on disk and the engines that can run them. */
export function useLibrary(client: HarnassClient | null) {
  const [library, setLibrary] = useState<LibraryResponse | null>(null);
  const [engines, setEngines] = useState<EnginesResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(
    async (again = false) => {
      if (!client) return;
      try {
        const models = await client.library(again);
        setLibrary(models);
        setEngines(await client.listEngines());
        setError(null);
      } catch (err) {
        setError(message(err));
      }
    },
    [client],
  );
  useEffect(() => void refresh(), [refresh]);
  return { library, engines, error, refresh };
}

/** The official builds. They are asked for when the Models screen is opened. */
export function useOfficialEngines(client: HarnassClient | null, open: boolean) {
  const [official, setOfficial] = useState<OfficialEngines | null>(null);
  const [checking, setChecking] = useState(false);

  const load = useCallback(
    async (again = false) => {
      if (!client) return;
      if (again) setChecking(true);
      // Without an answer the page shows what it showed before
      const next = await client.officialEngines(again).catch(() => null);
      if (next) setOfficial(next);
      if (again) setChecking(false);
    },
    [client],
  );
  useEffect(() => {
    if (open) void load();
  }, [open, load]);
  return { official, checking, load };
}

export type Official = ReturnType<typeof useOfficialEngines>;

export interface ModelDraft {
  model: LibraryItem;
  settings: ModelSettings;
  /** What the settings mean for the engine */
  plan: ModelSettingsResponse;
  changed: boolean;
  memory: MemoryEstimate | null;
  memoryError: string | null;
  change: (next: ModelSettings) => void;
  reset: () => void;
  save: () => Promise<void>;
}

/** The settings of one model while they are being changed, with the memory they would need. */
export function useModelDraft(
  client: HarnassClient | null,
  model: LibraryItem | null,
  onSaved: () => void,
): { draft: ModelDraft | null; reload: () => void } {
  const [plan, setPlan] = useState<ModelSettingsResponse | null>(null);
  const [saved, setSaved] = useState<ModelSettings | null>(null);
  const [settings, setSettings] = useState<ModelSettings | null>(null);
  const [memory, setMemory] = useState<MemoryEstimate | null>(null);
  const [memoryError, setMemoryError] = useState<string | null>(null);
  const modelId = model?.id;
  const latest = useRef(0);
  const [round, setRound] = useState(0);
  const reload = useCallback(() => setRound((n) => n + 1), []);

  useEffect(() => {
    setPlan(null);
    setSettings(null);
    setMemory(null);
    setMemoryError(null);
    if (!client || !modelId) return;
    let gone = false;
    void client
      .modelSettings(modelId)
      .then((found) => {
        if (gone) return;
        setPlan(found);
        setSaved(found.settings);
        setSettings(found.settings);
      })
      .catch((err) => !gone && setMemoryError(message(err)));
    return () => {
      gone = true;
    };
  }, [client, modelId, round]);

  // The engine works out the memory itself, which takes about a second, so typing comes first
  const load = settings && JSON.stringify(settings.load);
  useEffect(() => {
    if (!client || !modelId || !settings) return;
    const turn = ++latest.current;
    const timer = window.setTimeout(async () => {
      try {
        const next = await client.previewModelSettings(modelId, settings);
        if (turn !== latest.current) return;
        setPlan(next);
        if (next.problem) {
          setMemory(null);
          setMemoryError(null);
          return;
        }
        const found = await client.estimateMemory(modelId, settings.load);
        if (turn !== latest.current) return;
        setMemory(found);
        setMemoryError(null);
      } catch (err) {
        if (turn !== latest.current) return;
        setMemory(null);
        setMemoryError(message(err));
      }
    }, 400);
    return () => window.clearTimeout(timer);
  }, [client, modelId, load]);

  if (!client || !model || !settings || !plan) return { draft: null, reload };
  const draft: ModelDraft = {
    model,
    settings,
    plan,
    changed: JSON.stringify(settings) !== JSON.stringify(saved),
    memory,
    memoryError,
    change: setSettings,
    reset: () => setSettings(plan.standard),
    save: async () => {
      const done = await client.saveModelSettings(model.id, settings);
      setSaved(settings);
      setPlan(done);
      onSaved();
    },
  };
  return { draft, reload };
}
