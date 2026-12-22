import { useEffect, useState } from "react";
import type { LiveTurn } from "../../state/liveTurn";
import { describeTool, formatSeconds } from "../../utils/describe";

function useNow(active: boolean): number {
  const [now, setNow] = useState(() => performance.now());
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => setNow(performance.now()), 500);
    return () => window.clearInterval(timer);
  }, [active]);
  return now;
}

function runningLabel(turn: LiveTurn): string {
  const last = turn.answer.parts[turn.answer.parts.length - 1];
  const running = last?.kind === "tools" ? last.items.find((i) => !i.result) : undefined;
  return running ? describeTool(running) : "Working";
}

/** What is happening right now, with a bar while the model reads the prompt. */
export function TurnStatus({ turn }: { turn: LiveTurn }) {
  const now = useNow(true);
  const waited = Math.max(0, (now - turn.stageStartedAt) / 1000);
  const total = Math.max(0, (now - turn.startedAt) / 1000);
  if (turn.stage === "approval") return null;

  if (turn.stage === "preparing" || turn.stage === "reading") {
    const { progress, expectedSeconds } = turn;
    // Exact when the engine reports it; otherwise guessed from the last reading speed
    const fraction = progress
      ? progress.fraction
      : expectedSeconds
        ? Math.min(0.95, waited / expectedSeconds)
        : null;
    const left = progress
      ? progress.secondsLeft
      : expectedSeconds
        ? expectedSeconds - waited
        : null;
    const percent = fraction === null ? null : Math.round(fraction * 100);
    return (
      <div className="turn-status" role="status" aria-label="Model processing status">
        <div className="turn-status-line">
          <span>{turn.step > 1 ? "Reading the results" : "Reading your message"}</span>
          <span className="grow" />
          <span className="muted">
            {percent !== null && `${percent}%`}
            {left !== null && left >= 1 && ` · about ${formatSeconds(left)} left`}
            {percent === null && waited >= 3 && formatSeconds(waited)}
          </span>
        </div>
        <div
          className={`progress-track ${percent === null ? "unknown" : ""}`}
          role="progressbar"
          aria-label="Reading progress"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={percent ?? undefined}
        >
          <div className="progress-fill" style={percent === null ? undefined : { width: `${percent}%` }} />
        </div>
      </div>
    );
  }

  const label =
    turn.stage === "thinking" ? "Thinking" : turn.stage === "writing" ? "Writing" : runningLabel(turn);
  return (
    <div className="turn-status" role="status" aria-label="Model processing status">
      <div className="turn-status-line">
        <span className="spinner" aria-hidden="true" />
        <span className="turn-status-label">{label}</span>
        <span className="muted">{formatSeconds(total)}</span>
      </div>
    </div>
  );
}
