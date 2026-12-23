import { useEffect, useState } from "react";
import { ArrowDownToLine, Pause, Play, RotateCcw, X } from "lucide-react";
import type { ModelDownload } from "../../api/client";
import { useMenu } from "../../components/Menu";
import { DeleteButton } from "../sidebar/SessionRow";
import { formatBytes, formatDuration } from "./parts";
import type { Downloads } from "./useModelSearch";

export const downloadedShare = (d: ModelDownload) => (d.size ? Math.floor((d.received / d.size) * 100) : 0);

function progressText(d: ModelDownload): string {
  const amount = `${formatBytes(d.received)} of ${formatBytes(d.size)}`;
  if (d.state === "paused") return `Paused · ${amount}`;
  if (d.note) return `${d.note} · ${amount}`;
  if (!d.speed) return amount;
  const left = d.seconds_left === null ? "" : ` · about ${formatDuration(d.seconds_left)} left`;
  return `${amount} · ${formatBytes(d.speed)}/s${left}`;
}

const ACTIONS: Record<Exclude<ModelDownload["state"], "done">, [string, typeof Pause]> = {
  running: ["Pause", Pause],
  paused: ["Continue", Play],
  failed: ["Try again", RotateCcw],
};

function DownloadRow({
  item,
  downloads,
  onShow,
}: {
  item: ModelDownload;
  downloads: Downloads;
  onShow: (modelId: string) => void;
}) {
  const [problem, setProblem] = useState("");
  const run = (work: Promise<void>) => {
    setProblem("");
    return work.catch((err) => setProblem(err instanceof Error ? err.message : String(err)));
  };
  const what = `${item.name} ${item.label}`;
  const done = item.state === "done";
  const [action, ActionIcon] = ACTIONS[item.state === "done" ? "running" : item.state];
  return (
    <li className="download">
      <div className="field-row">
        <span className="download-name">
          <strong title={item.repo}>{item.name}</strong>
          <span className="tag">{item.label}</span>
        </span>
        {!done && (
          // One button for all three, so the keyboard stays on it when its meaning changes
          <button
            type="button"
            className="btn small"
            aria-label={`${action}: ${what}`}
            onClick={() => void run(item.state === "running" ? downloads.pause(item.id) : downloads.goOn(item.id))}
          >
            <ActionIcon size={13} />
            {action}
          </button>
        )}
        {done && item.model_id && (
          <button type="button" className="btn small" onClick={() => onShow(item.model_id)}>
            Show in library
          </button>
        )}
        {done ? (
          <button
            type="button"
            className="ghost-btn"
            aria-label={`Take ${what} off this list`}
            title="Take off this list. The model stays."
            onClick={() => void run(downloads.remove(item.id))}
          >
            <X size={15} />
          </button>
        ) : (
          <DeleteButton what={`the download of ${what}`} onDelete={() => run(downloads.remove(item.id))} />
        )}
      </div>
      {!done && (
        <div
          className="progress-track"
          role="progressbar"
          aria-label={`Download of ${what}`}
          aria-valuenow={downloadedShare(item)}
          aria-valuemin={0}
          aria-valuemax={100}
        >
          <div className="progress-fill" style={{ width: `${downloadedShare(item)}%` }} />
        </div>
      )}
      {item.error || problem ? (
        <p className="error-text" role="alert">
          {problem || item.error}
        </p>
      ) : (
        <p className="hint">{done ? `Done · ${formatBytes(item.size)}` : progressText(item)}</p>
      )}
    </li>
  );
}

/** Opens the list of downloads. Says how far they are, so it helps on every screen. */
export function DownloadsButton({
  downloads,
  onShow,
}: {
  downloads: Downloads;
  /** Open a finished model in the library */
  onShow: (modelId: string) => void;
}) {
  const { open, setOpen, close, rootRef, buttonRef } = useMenu();
  // Everywhere, because the button that had the keyboard can go away with its download
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && close();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open, close]);
  const { items } = downloads;
  const running = items.filter((d) => d.state === "running");
  const failed = items.some((d) => d.state === "failed");
  const paused = items.some((d) => d.state === "paused");
  const total = running.reduce((sum, d) => sum + d.size, 0);
  const share = total ? Math.floor((running.reduce((sum, d) => sum + d.received, 0) / total) * 100) : 0;
  const text = running.length ? `${share}%` : failed ? "Stopped" : paused ? "Paused" : "";
  return (
    <div className="downloads" ref={rootRef}>
      <button
        ref={buttonRef}
        type="button"
        className={`chip ${text ? (failed && !running.length ? "careful" : "on") : ""}`}
        aria-expanded={open}
        aria-label={text ? `Downloads: ${text}` : "Downloads"}
        title="Downloads"
        onClick={() => (open ? close() : setOpen(true))}
      >
        <ArrowDownToLine size={14} />
        {text || "Downloads"}
      </button>
      {open && (
        <section className="menu downloads-panel" aria-label="Downloads">
          {items.length === 0 ? (
            <p className="menu-text">Nothing is being downloaded.</p>
          ) : (
            <ul>
              {items.map((item) => (
                <DownloadRow
                  key={item.id}
                  item={item}
                  downloads={downloads}
                  onShow={(id) => {
                    setOpen(false);
                    onShow(id);
                  }}
                />
              ))}
            </ul>
          )}
        </section>
      )}
    </div>
  );
}
