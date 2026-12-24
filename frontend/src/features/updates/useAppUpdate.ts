import { useCallback, useEffect, useRef, useState } from "react";
import { type AppInstall, type AppUpdate, type HarnassClient, restartApp } from "../../api/client";

const AFTER_START_MS = 2_000;
// The backend asks GitHub at most once a day, so this only has to come round often enough
const AGAIN_MS = 3_600_000;
const LOOK_MS = 500;
// The window writes what it remembers to the disk half a second later
const REMEMBER_MS = 700;
const DISMISSED_KEY = "harnass_update_dismissed";

const message = (err: unknown) => (err instanceof Error ? err.message : String(err));

export interface AppUpdates {
  /** The newest answer, or null before the first one */
  update: AppUpdate | null;
  /** What the sidebar tells about, unless it was waved away */
  notice: AppUpdate | null;
  dismiss: () => void;
  /** Read what is known, without asking GitHub again */
  read: () => Promise<void>;
  /** Ask GitHub now, because the user wants to know */
  check: () => Promise<AppUpdate>;
  /** How far getting the new version is */
  install: AppInstall | null;
  /** Get the new version. If nothing is in the way then, it is installed and the app starts again */
  start: () => void;
  cancel: () => void;
  /** Install what was downloaded, and start the app again */
  finish: () => void;
  /** What a restart would break off, in a sentence */
  inTheWay: string | null;
  /** The new version is installed, but the app could not start itself again */
  stuck: boolean;
}

/**
 * `daily` is the user's setting: without it the app never asks GitHub by itself. `beforeRestart`
 * keeps what would be lost.
 */
export function useAppUpdate(
  client: HarnassClient | null,
  daily: boolean,
  { inTheWay = null, beforeRestart }: { inTheWay?: string | null; beforeRestart?: () => void } = {},
): AppUpdates {
  const [update, setUpdate] = useState<AppUpdate | null>(null);
  const [dismissed, setDismissed] = useState(() => window.localStorage.getItem(DISMISSED_KEY));
  const [install, setInstall] = useState<AppInstall | null>(null);
  const [stuck, setStuck] = useState(false);
  // The user pressed "Update now", and the download is not done yet
  const goOn = useRef(false);
  const now = useRef({ inTheWay, beforeRestart });
  now.current = { inTheWay, beforeRestart };

  const read = useCallback(async () => {
    // Nothing is shown when this fails: it is not what the user came for
    const found = await client?.appUpdate().catch(() => null);
    if (found) setUpdate(found);
  }, [client]);

  useEffect(() => {
    if (!client) return;
    let again: number | undefined;
    const first = window.setTimeout(() => {
      void read();
      if (daily) again = window.setInterval(() => void read(), AGAIN_MS);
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

  const busy = install?.state === "downloading" || install?.state === "installing";
  useEffect(() => {
    if (!client || !busy) return;
    const timer = window.setInterval(() => {
      void client.appInstall().then(setInstall).catch(() => {});
    }, LOOK_MS);
    return () => window.clearInterval(timer);
  }, [client, busy]);

  /** Tell the backend what to do. What it refuses is shown in the place of the button */
  const tell = useCallback(
    (work: Promise<AppInstall>) =>
      work.then(setInstall).catch((err) =>
        setInstall((before) => ({
          state: "", version: "", received: 0, size: 0, asks_password: false, command: "",
          ...before, problem: message(err),
        })),
      ),
    [],
  );
  const finish = useCallback(() => void tell(client!.installApp()), [client, tell]);

  const state = install?.state;
  useEffect(() => {
    if (state === "ready" && goOn.current && !now.current.inTheWay) finish();
    if (state !== "downloading") goOn.current = false;
    if (state !== "installed") return;
    now.current.beforeRestart?.();
    const timer = window.setTimeout(() => void restartApp().catch(() => setStuck(true)), REMEMBER_MS);
    return () => window.clearTimeout(timer);
  }, [state, finish]);

  const start = () => {
    window.localStorage.removeItem(DISMISSED_KEY);
    setDismissed(null);
    goOn.current = true;
    void tell(client!.downloadApp());
  };
  const cancel = () => void tell(client!.cancelAppInstall());

  const news = Boolean(update?.just_installed || (daily && update?.newer));
  const waved = update?.latest === dismissed;
  const notice = install?.state || install?.problem || (news && !waved) ? update : null;
  const dismiss = () => {
    if (!update) return;
    window.localStorage.setItem(DISMISSED_KEY, update.latest);
    setDismissed(update.latest);
    setInstall(null);
  };
  return { update, notice, dismiss, read, check, install, start, cancel, finish, inTheWay, stuck };
}
