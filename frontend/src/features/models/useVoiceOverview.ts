import { useCallback, useEffect, useState } from "react";
import type { HarnassClient } from "../../api/client";
import type { VoiceOverview } from "../../api/v049";

const LOOK_MS = 700;

/** Whether something is being downloaded, so the page has to look again soon. */
export function isGetting(voice: VoiceOverview | null): boolean {
  if (!voice) return false;
  return (
    Object.values(voice.getting).some((g) => g.running) || voice.models.some((m) => m.download?.state === "running")
  );
}

/** Engines and models for speaking and listening. Looks again while something is being downloaded. */
export function useVoiceOverview(client: HarnassClient | null) {
  const [voice, setVoice] = useState<VoiceOverview | null>(null);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState("");

  const act = useCallback(async (work: Promise<VoiceOverview> | undefined) => {
    if (!work) return;
    try {
      setVoice(await work);
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);
  const check = useCallback(() => {
    setChecking(true);
    void act(client?.voice(true)).finally(() => setChecking(false));
  }, [act, client]);

  useEffect(() => {
    void act(client?.voice());
  }, [act, client]);

  const getting = isGetting(voice);
  useEffect(() => {
    if (!getting) return;
    const timer = window.setInterval(() => void act(client?.voice()), LOOK_MS);
    return () => window.clearInterval(timer);
  }, [act, client, getting]);

  return { voice, checking, error, act, check };
}
