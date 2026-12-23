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
  /** What is remembered for this model */
  saved: ModelSettings;
  /** What the settings mean for the engine */
  plan: ModelSettingsResponse;
  memory: MemoryEstimate | null;
  memoryError: string | null;
  /** The memory shown is still the one of the settings before */
  stale: boolean;
  change: (patch: Partial<ModelSettings["load"]>) => void;
  answer: (patch: Partial<ModelSettings["answer"]>) => void;
  /** Saves right away what is still waiting to be saved */
  flush: () => Promise<void>;
}

/** How long after the last change the settings are saved, where they save themselves */
const SAVE_AFTER_MS = 600;

/**
 * The settings of one model while they are being changed, with the memory they would need.
 * With `remember`, changes are saved by themselves. Without it they are a draft for one load,
 * which starts with what the model runs with.
 */
export function useModelDraft(
  client: HarnassClient | null,
  model: LibraryItem | null,
  { remember, onSaved }: { remember: boolean; onSaved?: () => void },
): { draft: ModelDraft | null; error: string | null; reload: () => void } {
  const [found, setFound] = useState<{ id: string; plan: ModelSettingsResponse } | null>(null);
  const [saved, setSaved] = useState<ModelSettings | null>(null);
  const [settings, setSettings] = useState<ModelSettings | null>(null);
  const [estimate, setEstimate] = useState<{ memory: MemoryEstimate | null; error: string | null; of: string }>({
    memory: null,
    error: null,
    of: "",
  });
  const [error, setError] = useState<string | null>(null);
  const modelId = model?.id;
  const latest = useRef(0);
  const [round, setRound] = useState(0);
  // What waits to be saved. It is saved as well when the settings are closed or another model is picked
  const waiting = useRef<{ id: string; settings: ModelSettings } | null>(null);
  const done = useRef(onSaved);
  done.current = onSaved;

  const flush = useCallback(async () => {
    const next = waiting.current;
    waiting.current = null;
    if (!client || !next) return;
    try {
      await client.saveModelSettings(next.id, next.settings);
      setSaved(next.settings);
      setError(null);
      done.current?.();
    } catch (err) {
      setError(message(err));
    }
  }, [client]);
  const reload = useCallback(() => {
    waiting.current = null; // what the server saved counts
    setRound((n) => n + 1);
  }, []);

  useEffect(() => {
    setFound(null);
    setSettings(null);
    setEstimate({ memory: null, error: null, of: "" });
    setError(null);
    if (!client || !modelId) return;
    let gone = false;
    void client
      .modelSettings(modelId)
      .then((got) => {
        if (gone) return;
        const load = remember ? got.settings.load : (got.in_use ?? got.settings.load);
        setFound({ id: modelId, plan: got });
        setSaved(got.settings);
        setSettings({ load, answer: got.settings.answer });
      })
      .catch((err) => !gone && setError(message(err)));
    return () => {
      gone = true;
      void flush();
    };
  }, [client, modelId, round, remember, flush]);

  useEffect(() => {
    if (!waiting.current) return;
    const timer = window.setTimeout(() => void flush(), SAVE_AFTER_MS);
    return () => window.clearTimeout(timer);
  }, [settings, flush]);

  // The engine works out the memory itself, which takes about a second, so typing comes first
  const load = settings ? JSON.stringify(settings.load) : "";
  useEffect(() => {
    if (!client || !modelId || !settings || found?.id !== modelId) return;
    const turn = ++latest.current;
    const timer = window.setTimeout(async () => {
      try {
        const plan = await client.previewModelSettings(modelId, settings);
        if (turn !== latest.current) return;
        setFound({ id: modelId, plan });
        if (plan.problem) {
          setEstimate({ memory: null, error: null, of: load });
          return;
        }
        const memory = await client.estimateMemory(modelId, settings.load);
        if (turn !== latest.current) return;
        setEstimate({ memory, error: null, of: load });
      } catch (err) {
        if (turn !== latest.current) return;
        setEstimate({ memory: null, error: message(err), of: load });
      }
    }, 400);
    return () => window.clearTimeout(timer);
  }, [client, modelId, load]);

  if (!client || !model || !settings || !saved || found?.id !== model.id) return { draft: null, error, reload };
  const change = (next: ModelSettings) => {
    if (remember) waiting.current = { id: model.id, settings: next };
    setSettings(next);
  };
  const draft: ModelDraft = {
    model,
    settings,
    saved,
    plan: found.plan,
    memory: estimate.memory,
    memoryError: estimate.error,
    stale: estimate.of !== load,
    change: (patch) => change({ ...settings, load: { ...settings.load, ...patch } }),
    answer: (patch) => change({ ...settings, answer: { ...settings.answer, ...patch } }),
    flush,
  };
  return { draft, error, reload };
}
