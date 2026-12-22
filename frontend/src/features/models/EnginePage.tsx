import { useState } from "react";
import { Cpu, Download } from "lucide-react";
import type { EngineOverview, EnginesResponse } from "../../api/client";
import { formatBytes } from "./parts";

/** Which copy of llama.cpp runs the models. */
export function EnginePage({
  engines,
  chosen,
  custom,
  download,
  onChoose,
  onChangeCustom,
  onDownload,
}: {
  engines: EnginesResponse | null;
  /** Path the user chose, or empty for the best one */
  chosen: string;
  custom: string[];
  download: EngineOverview["download"] | null;
  onChoose: (path: string) => void;
  onChangeCustom: (paths: string[]) => Promise<void>;
  onDownload: () => void;
}) {
  const [path, setPath] = useState("");
  const list = engines?.engines ?? [];
  const running = download?.running ?? false;
  const percent = download?.size ? Math.round((download.received / download.size) * 100) : 0;
  return (
    <>
      <header className="topbar">
        <h1>Engine</h1>
        <span className="muted">The program that runs your models</span>
      </header>
      <div className="models-page">
        {list.length === 0 && engines && (
          <p>There is no engine on this computer yet. Download llama.cpp to run models in this app.</p>
        )}
        <div className="cards">
          {list.map((engine) => (
            <label key={engine.path} className={`card choice ${engine.path === engines?.active ? "on" : ""}`}>
              <input
                type="radio"
                name="engine"
                checked={engine.path === engines?.active}
                disabled={Boolean(engine.problem)}
                onChange={() => onChoose(engine.path)}
              />
              <span className="card-text">
                <strong>
                  {engine.name}
                  {engine.version && <span className="muted"> · llama.cpp {engine.version}</span>}
                </strong>
                <small className="path">{engine.path}</small>
                {engine.problem && <small className="error-text">{engine.problem}</small>}
              </span>
              <span className={`tag ${engine.gpu ? "ok" : ""}`}>
                {engine.gpu ? "Uses the graphics chip" : "Processor only"}
              </span>
              {custom.includes(engine.path) && (
                <button
                  type="button"
                  className="btn small"
                  onClick={() => void onChangeCustom(custom.filter((p) => p !== engine.path))}
                >
                  Remove
                </button>
              )}
            </label>
          ))}
        </div>
        {chosen && (
          <button type="button" className="text-link" onClick={() => onChoose("")}>
            Always use the best one
          </button>
        )}

        <section className="card">
          <Download size={18} />
          <span className="card-text">
            <strong>Official llama.cpp</strong>
            <small>
              {running
                ? `Downloading ${download?.version ?? ""}: ${percent}% of ${formatBytes(download?.size ?? 0)}`
                : download?.error || "The newest build from GitHub, about 30 MB, with a check that it arrived unchanged."}
            </small>
            {running && (
              <span className="progress-track">
                <span className="progress-fill" style={{ width: `${percent}%` }} />
              </span>
            )}
          </span>
          <button type="button" className="btn" disabled={running} onClick={onDownload}>
            {list.some((e) => e.source === "official") ? "Look for a newer one" : "Download"}
          </button>
        </section>

        <form
          className="card"
          onSubmit={(e) => {
            e.preventDefault();
            void onChangeCustom([...custom, path.trim()]).then(() => setPath(""));
          }}
        >
          <Cpu size={18} />
          <label className="card-text">
            <strong>Your own llama-server</strong>
            <input
              className="input-line mono"
              placeholder="/home/you/llama.cpp/build/bin/llama-server"
              value={path}
              onChange={(e) => setPath(e.target.value)}
            />
          </label>
          <button type="submit" className="btn" disabled={!path.trim()}>
            Add
          </button>
        </form>
      </div>
    </>
  );
}
