import { useEffect, useState } from "react";
import type { SmallMistakes as LastRun } from "../../api/client";
import type { Harness } from "../../state/useHarness";

/** What the app knows how to put small mistakes into */
const CODE = /\.(py|[cm]?[jt]s|[jt]sx)$/i;

function Result({ run, onOpenFile }: { run: LastRun; onOpenFile?: (path: string) => void }) {
  const when = new Date(run.at).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  return (
    <>
      <p>{run.said}</p>
      {run.unnoticed.length > 0 && (
        <ul aria-label="No test noticed these">
          {run.unnoticed.map((mistake, at) => (
            <li key={at}>
              {onOpenFile ? (
                <button type="button" className="text-link" title="Open file in the editor" onClick={() => onOpenFile(mistake.file)}>
                  {mistake.file} line {mistake.line}
                </button>
              ) : (
                `${mistake.file} line ${mistake.line}`
              )}
              : <code>{mistake.old}</code> became <code>{mistake.new}</code>
            </li>
          ))}
        </ul>
      )}
      <p className={run.outdated ? "hint warn-text" : "hint"}>
        {when}.{run.outdated && " The files have changed since then."}
      </p>
    </>
  );
}

/** Mutation testing by hand, for all code that the chat has changed, and what it found the last time. */
export function SmallMistakes({ h, onOpenFile }: { h: Harness; onOpenFile?: (path: string) => void }) {
  const { client, live, snapshots } = h;
  const sessionId = h.activeSession?.id;
  const idle = live === null;
  const [run, setRun] = useState<LastRun | null>(null);
  useEffect(() => {
    if (!client || !sessionId) return;
    let current = true;
    client.getSmallMistakes(sessionId).then(
      (last) => current && setRun(last),
      () => current && setRun(null),
    );
    return () => {
      current = false;
    };
  }, [client, sessionId, idle, snapshots]);

  if (!snapshots.some((snap) => CODE.test(snap.target_path))) return null;
  const minutes = Math.max(1, Math.round((h.settings?.mutation_max_seconds ?? 300) / 60));
  return (
    <section className="small-mistakes" aria-label="Test the tests">
      {live?.mistakes ? (
        <div className="field-row">
          <span className="grow">{live.permissionPrompt ? "Waiting for your answer in the chat" : live.label}</span>
          <button type="button" className="btn" onClick={() => void h.stop()}>
            Stop
          </button>
        </div>
      ) : (
        <button type="button" className="btn" disabled={!idle} aria-describedby="about-mistakes" onClick={() => void h.trySmallMistakes()}>
          Try small mistakes now
        </button>
      )}
      <p className="hint" id="about-mistakes">
        Puts small mistakes into a copy of the code that this chat has changed, and runs the tests to see whether they notice.
        Your own files stay as they are. It can take {minutes === 1 ? "a minute" : `${minutes} minutes`}.
      </p>
      {run && !live?.mistakes && <Result run={run} onOpenFile={onOpenFile} />}
    </section>
  );
}
