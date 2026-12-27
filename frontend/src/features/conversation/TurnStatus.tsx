import { useEffect, useRef, useState } from "react";
import type { LiveTurn } from "../../state/liveTurn";
import { useLiveTokenSpeed } from "../../utils/appearance";
import { describeTool, formatSeconds } from "../../utils/describe";

const SPEED_WINDOW_MS = 3000;

function useNow(active: boolean): number {
  const [now, setNow] = useState(() => performance.now());
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => setNow(performance.now()), 500);
    return () => window.clearInterval(timer);
  }, [active]);
  return now;
}

function exploreStatusLabel(turn: LiveTurn): string | null {
  if (!turn.explore) return null;
  const { reads, searches, maps, action } = turn.explore;
  const parts = [
    reads > 0 ? `${reads} read${reads === 1 ? "" : "s"}` : "",
    searches > 0 ? `${searches} search${searches === 1 ? "" : "es"}` : "",
    maps > 0 ? `${maps} map${maps === 1 ? "" : "s"}` : "",
  ].filter(Boolean);
  const counts = parts.length ? ` (${parts.join(", ")})` : "";
  return `Exploring${counts}${action && action !== "Done" ? ` · ${action}` : ""}`;
}

function runningLabel(turn: LiveTurn): string {
  const explore = exploreStatusLabel(turn);
  if (explore) return explore;
  const last = turn.answer.parts[turn.answer.parts.length - 1];
  const running = last?.kind === "tools" ? last.items.find((i) => !i.result) : undefined;
  return running ? describeTool(running) : "Working";
}

/** A bar with what it stands for. Without a share, it moves to show that work goes on. */
function Progress({ label, share, note, kvStatus }: { label: string; share: number | null; note: string; kvStatus?: string }) {
  const percent = share === null ? null : Math.round(share * 100);
  const kvBadge = kvStatus === "Warm" || kvStatus === "Cold" || kvStatus === "Re-prefilled" ? kvStatus : "";
  return (
    <div className="turn-status" role="status" aria-label="Model processing status">
      <div className="turn-status-line">
        <span className="turn-status-label">{label}</span>
        {kvBadge && (
          <span
            className={`kv-badge ${kvBadge === "Warm" ? "warm" : "cold"}`}
            title={
              kvBadge === "Warm"
                ? "Reusing earlier conversation from KV cache"
                : "Reading prompt into KV cache"
            }
          >
            KV {kvBadge === "Re-prefilled" ? "Cold" : kvBadge}
          </span>
        )}
        <span className="grow" />
        <span className="muted">
          {[percent !== null && `${percent}%`, note].filter(Boolean).join(" · ")}
        </span>
      </div>
      <div
        className={`progress-track ${percent === null ? "unknown" : ""}`}
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent ?? undefined}
      >
        <div className="progress-fill" style={percent === null ? undefined : { width: `${percent}%` }} />
      </div>
    </div>
  );
}

/** What is happening right now, with a bar while a model loads or reads the prompt. */
export function TurnStatus({ turn }: { turn: LiveTurn }) {
  const [showLiveSpeed] = useLiveTokenSpeed();
  const now = useNow(true);
  const speedSamples = useRef<{ key: number; samples: Array<{ t: number; chars: number }> }>({
    key: -1,
    samples: [],
  });
  const waited = Math.max(0, (now - turn.stageStartedAt) / 1000);
  const total = Math.max(0, (now - turn.startedAt) / 1000);
  if (turn.stage === "approval") return null;
  const waiting = waited >= 3 ? formatSeconds(waited) : "";

  if (turn.stage === "loading" && turn.loading) {
    const { model, fraction } = turn.loading;
    return <Progress label={`Loading ${model}`} share={fraction || null} note={waiting} />;
  }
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
    return (
      <Progress
        label={`Reading ${turn.step > 1 ? "the results" : (turn.reads ?? "your message")}`}
        share={fraction}
        kvStatus={turn.kvStatus}
        note={left !== null && left >= 1 ? `about ${formatSeconds(left)} left` : fraction === null ? waiting : ""}
      />
    );
  }

  const label =
    turn.stage === "app" || turn.stage === "drafting"
      ? turn.label
      : turn.stage === "thinking" ? "Thinking" : turn.stage === "writing" ? "Writing" : runningLabel(turn);
  const streaming = (turn.stage === "thinking" || turn.stage === "writing") && turn.firstTokenAt !== undefined;
  let liveSpeed: number | null = null;
  if (showLiveSpeed && streaming) {
    const genSeconds = (now - turn.firstTokenAt!) / 1000;
    const chars = turn.writtenChars ?? 0;
    const key = turn.firstTokenAt!;
    const buf = speedSamples.current;
    if (buf.key !== key || (buf.samples.length > 0 && chars < buf.samples[buf.samples.length - 1].chars)) {
      buf.key = key;
      buf.samples = [{ t: key, chars: 0 }];
    }
    const last = buf.samples[buf.samples.length - 1];
    if (!last || (now > last.t && (now - last.t >= 200 || chars > last.chars))) {
      buf.samples.push({ t: now, chars });
    }
    const cutoff = now - SPEED_WINDOW_MS;
    while (buf.samples.length > 2 && buf.samples[1].t <= cutoff) {
      buf.samples.shift();
    }
    const oldest = buf.samples[0];
    const dt = (now - oldest.t) / 1000;
    const dChars = chars - oldest.chars;
    const estTokens = chars / 4;
    if (genSeconds >= 1.5 && dt >= 0.5 && dChars >= 0) {
      liveSpeed = dChars / 4 / dt;
    } else if (genSeconds >= 0.4 && estTokens >= 1) {
      liveSpeed = estTokens / genSeconds;
    }
  }
  const meta = [
    liveSpeed !== null ? `~${liveSpeed.toFixed(1)} tok/s` : "",
    formatSeconds(turn.stage === "app" ? waited : total),
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <div className="turn-status" role="status" aria-label="Model processing status">
      <div className="turn-status-line">
        <span className="core busy" aria-hidden="true" />
        {turn.step > 1 && turn.stage !== "app" && (
          <span className="tag step-pill">Step {turn.step}</span>
        )}
        <span className="turn-status-label">{label}</span>
        <span className="muted">{meta}</span>
      </div>
    </div>
  );
}
