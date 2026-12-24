import { Check, Circle, LoaderCircle } from "lucide-react";
import { formatBytes, formatDuration } from "../models/parts";
import type { FirstSetupState } from "./useFirstSetup";
import "./setup.css";

const STEPS = ["engine", "model", "loading"] as const;

/** The first thing somebody without a model sees: one button that gets all that is needed. */
export function FirstSetup({ setup, onChoose }: { setup: FirstSetupState; onChoose: () => void }) {
  const { status, running } = setup;
  if (!running) {
    return (
      <div className="welcome">
        <h2>Set everything up with one click</h2>
        <p className="welcome-text">
          The app gets an engine that fits your computer, and a small model that chats, looks at pictures and uses
          tools. That is about 3 GB from GitHub and Hugging Face. Both are free, and they run on your own computer.
        </p>
        {status.problem && (
          <p className="welcome-text error-text" role="alert">
            {status.problem}
          </p>
        )}
        <div className="ideas">
          <button type="button" className="btn primary" onClick={setup.start}>
            {status.problem ? "Try again" : "Set everything up"}
          </button>
          <button type="button" className="btn" onClick={onChoose}>
            Choose a model myself
          </button>
        </div>
      </div>
    );
  }
  const at = STEPS.indexOf(status.step as (typeof STEPS)[number]);
  const share = status.size ? Math.floor((status.received / status.size) * 100) : 0;
  const names = {
    engine: "The engine, which runs the model",
    model: status.model ? `The model: ${status.model}` : "The model",
    loading: "Starting the model",
  };
  return (
    <div className="welcome">
      <h2>Setting everything up</h2>
      <ol className="setup-steps">
        {STEPS.map((step, n) => (
          <li key={step} aria-current={n === at ? "step" : undefined} className={n > at ? "later" : ""}>
            {n < at ? (
              <Check size={15} role="img" aria-label="Done" />
            ) : n === at ? (
              <LoaderCircle size={15} className="spin" aria-hidden="true" />
            ) : (
              <Circle size={15} aria-hidden="true" />
            )}
            <span>
              {names[step]}
              {n === at && step !== "loading" && (
                <>
                  <span
                    className="progress-track"
                    role="progressbar"
                    aria-label={names[step]}
                    aria-valuenow={share}
                    aria-valuemin={0}
                    aria-valuemax={100}
                  >
                    <span className="progress-fill" style={{ width: `${share}%` }} />
                  </span>
                  <span className="hint">
                    {status.size ? `${formatBytes(status.received)} of ${formatBytes(status.size)}` : "Looking what fits"}
                    {status.seconds_left ? `, about ${formatDuration(status.seconds_left)} left` : ""}
                  </span>
                </>
              )}
            </span>
          </li>
        ))}
      </ol>
      {status.step !== "loading" && (
        <button type="button" className="btn" onClick={setup.stop}>
          Stop
        </button>
      )}
      <p className="welcome-note">You can look around in the meantime. What is downloaded is kept if you stop.</p>
    </div>
  );
}
