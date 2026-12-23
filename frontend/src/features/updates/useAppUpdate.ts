import { useCallback, useEffect, useState } from "react";
import type { AppUpdate, HarnassClient } from "../../api/client";

const AFTER_START_MS = 5_000;
// The backend asks GitHub at most once a day, so this only has to come round often enough
const AGAIN_MS = 3_600_000;
const DISMISSED_KEY = "harnass_update_dismissed";

export interface AppUpdates {
  /** The newest answer, or null before the first one */
  update: AppUpdate | null;
  /** The newer version to tell about, unless it was waved away */
  notice: AppUpdate | null;
  dismiss: () => void;
  /** Read what is known, without asking GitHub again */
  read: () => Promise<void>;
  /** Ask GitHub now, because the user wants to know */
  check: () => Promise<AppUpdate>;
}

/** `daily` is the user's setting: without it the app never asks by itself. */
export function useAppUpdate(client: HarnassClient | null, daily: boolean): AppUpdates {
  const [update, setUpdate] = useState<AppUpdate | null>(null);
  const [dismissed, setDismissed] = useState(() => window.localStorage.getItem(DISMISSED_KEY));

  const read = useCallback(async () => {
    // Nothing is shown when this fails: it is not what the user came for
    const found = await client?.appUpdate().catch(() => null);
    if (found) setUpdate(found);
  }, [client]);

  useEffect(() => {
    if (!client || !daily) return;
    let again: number | undefined;
    const first = window.setTimeout(() => {
      void read();
      again = window.setInterval(() => void read(), AGAIN_MS);
    }, AFTER_START_MS);
    return () => {
      window.clearTimeout(first);
      window.clearInterval(again);
    };
  }, [client, daily, read]);

  const check = useCallback(async () => {
    const found = await client!.appUpdate(true);
    setUpdate(found);
    return found;
  }, [client]);

  const notice = daily && update?.newer && update.latest !== dismissed ? update : null;
  const dismiss = () => {
    if (!update) return;
    window.localStorage.setItem(DISMISSED_KEY, update.latest);
    setDismissed(update.latest);
  };
  return { update, notice, dismiss, read, check };
}
