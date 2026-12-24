import { useCallback, useEffect, useRef, useState } from "react";
import type { HarnassClient, HubSearch, ModelDownloads, SearchSort } from "../../api/client";

const message = (err: unknown) => (err instanceof Error ? err.message : String(err));
const TYPING_PAUSE_MS = 450;

export interface SearchQuery {
  words: string;
  sort: SearchSort;
  /** Only models that fit into the memory of this computer */
  fits: boolean;
}

/** Models on Hugging Face. Asks nothing before its page is open, and keeps the answer afterwards. */
export function useModelSearch(client: HarnassClient | null, open: boolean) {
  const [query, setQuery] = useState<SearchQuery>({ words: "", sort: "best", fits: true });
  const [found, setFound] = useState<HubSearch | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [chosen, setChosen] = useState<string | null>(null);
  const [round, setRound] = useState(0);
  const answered = useRef("");
  const lastWords = useRef("");

  const key = JSON.stringify([query, round]);
  const current = useRef(key);
  current.current = key;

  useEffect(() => {
    if (!client || !open || answered.current === key) return;
    const wait = query.words === lastWords.current ? 0 : TYPING_PAUSE_MS;
    setBusy(true);
    const timer = window.setTimeout(async () => {
      lastWords.current = query.words;
      try {
        const next = await client.searchHub(query);
        if (current.current !== key) return;
        setFound(next);
        setChosen(null);
        setError(null);
      } catch (err) {
        if (current.current !== key) return;
        setError(message(err));
      }
      answered.current = key;
      setBusy(false);
    }, wait);
    return () => window.clearTimeout(timer);
  }, [client, open, key]);

  const more = useCallback(async () => {
    if (!client || !found?.next) return;
    setBusy(true);
    try {
      const next = await client.searchHub(query, found.next);
      if (current.current !== key) return;
      const known = new Set(found.models.map((m) => m.repo));
      setFound({
        ...next,
        models: [...found.models, ...next.models.filter((m) => !known.has(m.repo))],
        too_big: found.too_big + next.too_big,
        for_other_programs: found.for_other_programs + next.for_other_programs,
      });
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }, [client, found, key]);

  return {
    query,
    change: useCallback((part: Partial<SearchQuery>) => setQuery((q) => ({ ...q, ...part })), []),
    found,
    error,
    busy,
    chosen,
    choose: setChosen,
    more,
    retry: useCallback(() => setRound((n) => n + 1), []),
  };
}
export type ModelSearch = ReturnType<typeof useModelSearch>;

/** Downloads run on in the background, so this looks after them on every screen. */
export function useDownloads(client: HarnassClient | null) {
  const [state, setState] = useState<ModelDownloads | null>(null);
  const [round, setRound] = useState(0);
  const running = state?.items.some((d) => d.state === "running") ?? false;

  useEffect(() => {
    if (!client) return;
    let gone = false;
    let timer = 0;
    const ask = async () => {
      if (document.visibilityState !== "hidden") {
        const next = await client.modelDownloads().catch(() => null);
        if (gone) return;
        if (next) setState(next);
      }
      if (running) timer = window.setTimeout(ask, 1000);
    };
    void ask();
    return () => {
      gone = true;
      window.clearTimeout(timer);
    };
  }, [client, running, round]);

  /** Do something with a download. A problem is for the caller to show */
  const act = useCallback(async (work: Promise<ModelDownloads> | undefined) => {
    try {
      const next = await work;
      if (next) setState(next);
    } finally {
      setRound((n) => n + 1);
    }
  }, []);

  return {
    items: state?.items ?? [],
    folder: state?.folder ?? "",
    freeBytes: state?.free_bytes ?? 0,
    finished: state?.items.filter((d) => d.state === "done").length ?? 0,
    /** Look again, because something else started or ended a download */
    refresh: useCallback(() => setRound((n) => n + 1), []),
    start: useCallback((repo: string, option: string) => act(client?.startModelDownload(repo, option)), [client, act]),
    pause: useCallback((id: string) => act(client?.pauseModelDownload(id)), [client, act]),
    goOn: useCallback((id: string) => act(client?.continueModelDownload(id)), [client, act]),
    remove: useCallback((id: string) => act(client?.removeModelDownload(id)), [client, act]),
  };
}
export type Downloads = ReturnType<typeof useDownloads>;
