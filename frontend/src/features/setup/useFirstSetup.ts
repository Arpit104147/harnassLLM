import { useCallback, useEffect, useRef, useState } from "react";
import type { HarnassClient, SetupStatus } from "../../api/client";

const LOOK_MS = 500;
const NOTHING: SetupStatus = { step: "", model: "", received: 0, size: 0, seconds_left: null, problem: "", model_id: "" };

/**
 * The first start with one button. The backend does the work, so it goes on while the user looks
 * around. `wanted` is false as soon as there is a model. `onStep` is told about every new step.
 */
export function useFirstSetup(client: HarnassClient | null, wanted: boolean, onStep: (status: SetupStatus) => void) {
  const [status, setStatus] = useState(NOTHING);
  const running = status.step !== "" && status.step !== "done";
  const tell = useRef(onStep);
  tell.current = onStep;

  // It may be running already, when the page was loaded again
  useEffect(() => {
    if (client && wanted) void client.setupStatus().then(setStatus).catch(() => {});
  }, [client, wanted]);
  useEffect(() => {
    if (!client || !running) return;
    const timer = window.setInterval(() => void client.setupStatus().then(setStatus).catch(() => {}), LOOK_MS);
    return () => window.clearInterval(timer);
  }, [client, running]);
  useEffect(() => {
    if (status.step) tell.current(status);
    // Only a new step is news, the numbers change all the time
  }, [status.step]);

  const run = useCallback(
    (work: Promise<SetupStatus> | undefined) =>
      void work
        ?.then(setStatus)
        .catch((err) => setStatus({ ...NOTHING, problem: err instanceof Error ? err.message : String(err) })),
    [],
  );
  return {
    status,
    running,
    start: useCallback(() => run(client?.startSetup()), [client, run]),
    stop: useCallback(() => run(client?.stopSetup()), [client, run]),
  };
}
export type FirstSetupState = ReturnType<typeof useFirstSetup>;
