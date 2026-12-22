import { Gauge } from "lucide-react";
import type { EngineOverview } from "../../api/client";
import { formatSeconds } from "../../utils/describe";

/** Tries a few ways to run a model and shows how fast each one was. */
export function TuningCard({
  tuning,
  modelId,
  onStart,
  onStop,
}: {
  tuning: EngineOverview["tuning"] | null;
  modelId: string;
  onStart: () => void;
  onStop: () => void;
}) {
  const mine = tuning?.model_id === modelId ? tuning : null;
  const running = mine?.running ?? false;
  const measured = mine?.trials.filter((t) => t.seconds !== null || t.problem) ?? [];
  return (
    <section className="tuning" aria-label="Fastest settings">
      <div className="field-row">
        <Gauge size={15} />
        <strong>Fastest settings</strong>
        <span className="grow" />
        <button
          type="button"
          className="btn small"
          disabled={!running && tuning?.running}
          onClick={running ? onStop : onStart}
        >
          {running ? "Stop" : measured.length > 0 ? "Try again" : "Find them"}
        </button>
      </div>
      {!mine && (
        <p className="hint">
          Loads the model a few times in different ways and keeps the fastest. Takes a few minutes.
        </p>
      )}
      {mine && running && (
        <p className="hint" role="status">
          Trying {mine.current + 1} of {mine.trials.length}: {mine.trials[mine.current]?.label}
        </p>
      )}
      {mine?.error && <p className="error-text">{mine.error}</p>}
      {measured.length > 0 && (
        <ul className="plain-list">
          {mine?.trials.map((trial, idx) =>
            trial.seconds !== null || trial.problem ? (
              <li key={trial.label} className={idx === mine.best ? "best" : undefined}>
                <span>
                  {trial.label}
                  {idx === mine.best && <span className="tag ok">Fastest, saved</span>}
                </span>
                <span className="muted">
                  {trial.problem ||
                    `reads ${Math.round(trial.read_speed)}, writes ${trial.write_speed.toFixed(1)} tok/s · ` +
                      `${formatSeconds(trial.seconds ?? 0)} for an everyday answer`}
                </span>
              </li>
            ) : null,
          )}
        </ul>
      )}
    </section>
  );
}
