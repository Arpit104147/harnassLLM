import { Check, Circle, Cloud, Cpu, LoaderCircle } from "lucide-react";
import { formatBytes, formatDuration } from "../models/parts";
import type { FirstSetupState } from "./useFirstSetup";
import "./setup.css";

const STEPS = ["engine", "model", "loading"] as const;

/**
 * The first thing somebody without a model sees. One button gets all that is needed for this computer,
 * and with a key of an online service nothing has to be downloaded at all.
 */
export function FirstSetup({
  setup,
  onChoose,
  onKey,
}: {
  setup: FirstSetupState;
  onChoose: () => void;
  /** Opens the page of the settings where the key of a service is entered */
  onKey: () => void;
}) {
  const { status, running } = setup;
  if (!running) {
    return (
      <div className="welcome">
        <h2>Who should answer you?</h2>
        {status.problem && (
          <p className="welcome-text error-text" role="alert">
            {status.problem}
          </p>
        )}
        <div className="setup-ways">
          <section aria-labelledby="setup-here">
            <Cpu size={22} strokeWidth={1.7} aria-hidden="true" />
            <h3 id="setup-here">A model on this computer</h3>
            <p>
              Free and private, and later it works without internet. The app gets an engine that fits your computer and
              a small model that chats, looks at pictures and uses tools: about 3 GB.
            </p>
            <button type="button" className="btn primary" onClick={setup.start}>
              {status.problem ? "Try again" : "Set everything up"}
            </button>
            <button type="button" className="text-link" onClick={onChoose}>
              Choose a model myself
            </button>
          </section>
          <section aria-labelledby="setup-online">
            <Cloud size={22} strokeWidth={1.7} aria-hidden="true" />
            <h3 id="setup-online">An online service</h3>
            <p>
              Nothing is downloaded, so it also works well on a small computer. You need an API key, for example of
              OpenAI, Anthropic, Google or Sarvam. Your chats are sent to that company, and it can cost money.
            </p>
            <button type="button" className="btn primary" onClick={onKey}>
              Use my API key
            </button>
            <p className="hint">Later you find it in Settings, Model source.</p>
          </section>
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
