import { type ReactNode, useState } from "react";
import { AudioLines, Check, Download, Ear, Pause, RefreshCw } from "lucide-react";
import type { HarnassClient } from "../../api/client";
import type { VoiceEngine, VoiceModelRow, VoiceOverview } from "../../api/v049";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { BuildRow, checkedAt } from "./EnginePage";
import { formatMegabytes } from "./parts";
import { useVoiceOverview } from "./useVoiceOverview";

function Progress({ name, received, size }: { name: string; received: number; size: number }) {
  const percent = size ? Math.min(100, Math.round((received / size) * 100)) : 0;
  return (
    <span
      className="progress-track"
      role="progressbar"
      aria-label={`Downloading ${name}`}
      aria-valuenow={percent}
      aria-valuemin={0}
      aria-valuemax={100}
    >
      <span className="progress-fill" style={{ width: `${percent}%` }} />
    </span>
  );
}

/** One voice or listening model, with what can be done with it. */
function ModelLine({
  model,
  onChange,
  onUse,
}: {
  model: VoiceModelRow;
  onChange: (what: "get" | "pause" | "delete") => void;
  onUse: () => void;
}) {
  const { download } = model;
  const running = download?.state === "running";
  let action: ReactNode = null;
  if (download) {
    action = (
      <span className="field-row">
        <button type="button" className="btn small" onClick={() => onChange(running ? "pause" : "get")}>
          {running ? <Pause size={13} /> : <Download size={13} />}
          {running ? "Pause" : download.state === "failed" ? "Try again" : "Go on"}
        </button>
        <button type="button" className="btn small plain" onClick={() => onChange("delete")}>
          Cancel
        </button>
      </span>
    );
  } else if (model.installed) {
    action = (
      <span className="field-row">
        {model.chosen ? (
          <span className="latest">
            <Check size={14} /> In use
          </span>
        ) : (
          <button type="button" className="btn small" aria-label={`Use ${model.name}`} onClick={onUse}>
            Use
          </button>
        )}
        <button type="button" className="btn small plain" aria-label={`Delete ${model.name}`} onClick={() => onChange("delete")}>
          Delete
        </button>
      </span>
    );
  } else if (!model.missing) {
    action = (
      <button
        type="button"
        className="btn"
        aria-label={`Download ${formatMegabytes(model.size)}, ${model.name}`}
        onClick={() => onChange("get")}
      >
        <Download size={14} /> Download {formatMegabytes(model.size)}
      </button>
    );
  }
  return (
    <li aria-label={model.name}>
      <div className="card-text">
        <span className="engine-label">
          {model.does === "speak" ? <AudioLines size={14} /> : <Ear size={14} />}
          <strong>{model.name}</strong>
          <span className="tag version">{model.engine}</span>
        </span>
        <small>{model.about}</small>
        <small>
          {model.languages}
          {model.people.length > 1 && ` · ${model.people.length} voices`}
          {model.installed && ` · ${formatMegabytes(model.size)}`}
        </small>
        {model.missing && <small>{model.missing}</small>}
        {download && (
          <>
            <Progress name={model.name} received={download.received} size={download.size} />
            <small role="status">
              {download.error || download.note || `${formatMegabytes(download.received)} of ${formatMegabytes(download.size)}`}
            </small>
          </>
        )}
      </div>
      {action}
    </li>
  );
}

function EngineSection({
  engine,
  voice,
  onChange,
  onOwn,
}: {
  engine: VoiceEngine;
  voice: VoiceOverview;
  onChange: (kind: string, what: "get" | "back" | "remove") => void;
  onOwn: (path: string) => void;
}) {
  const [path, setPath] = useState(engine.own);
  const got = voice.getting[engine.name];
  // The rows show their progress like the ones of llama.cpp
  const download = got && {
    running: got.running, received: got.received, size: got.size, error: got.error, build: got.kind, version: "", finished: 0,
  };
  const program = engine.name === "audio.cpp" ? "audiocpp_server" : "whisper-server";
  return (
    <section aria-label={engine.name}>
      <h2>
        {engine.name}
        <span className="muted">
          {" "}
          {engine.version && `${engine.version} · `}
          {engine.does}
        </span>
      </h2>
      {engine.problem && <p className="error-text">{engine.problem}</p>}
      {got && !got.running && got.error && !engine.builds.some((b) => b.id === got.kind) && (
        <p className="error-text" role="alert">
          {got.error}
        </p>
      )}
      <ul className="engine-rows">
        {engine.builds.map((row) => (
          <BuildRow
            key={row.id}
            row={row}
            latest={engine.version}
            download={download ?? null}
            onDownload={() => onChange(row.id, "get")}
            onBack={() => onChange(row.id, "back")}
            onRemove={() => onChange(row.id, "remove")}
          />
        ))}
      </ul>
      <details className="voice-own" open={Boolean(engine.own)}>
        <summary>Use your own build of {engine.name}</summary>
        <form
          className="field-row"
          onSubmit={(e) => {
            e.preventDefault();
            onOwn(path.trim());
          }}
        >
          <input
            className="input-line mono grow"
            aria-label={`Path of your own ${program}`}
            placeholder={`/home/you/${engine.name}/build/bin/${program}`}
            value={path}
            onChange={(e) => setPath(e.target.value)}
          />
          <button type="submit" className="btn" disabled={path.trim() === engine.own}>
            {path.trim() ? "Use this one" : "Use the official one"}
          </button>
        </form>
        {engine.name === "whisper.cpp" && (
          <small className="muted">With a build for Vulkan, whisper.cpp uses the graphics chip too.</small>
        )}
        {engine.own_problem && <small className="error-text">{engine.own_problem}</small>}
      </details>
    </section>
  );
}

/** The engines and models for speaking and listening: what there is, what is here, and updates. */
export function VoiceModelsPage({
  client,
  programs,
  onSave,
  onSettings,
}: {
  client: HarnassClient | null;
  /** Engines that the user built */
  programs: Record<string, string>;
  onSave: (patch: { voice_speaker?: string; voice_person?: string; voice_listener?: string; voice_programs?: Record<string, string> }) => Promise<unknown>;
  onSettings: () => void;
}) {
  const { voice, checking, error, act, check } = useVoiceOverview(client);
  const [deleting, setDeleting] = useState<VoiceModelRow | null>(null);
  const save = (patch: Parameters<typeof onSave>[0]) => void act(onSave(patch).then(() => client!.voice()));
  const lines = (does: VoiceModelRow["does"]) => (
    <ul className="engine-rows">
      {voice?.models
        .filter((m) => m.does === does)
        .map((model) => (
          <ModelLine
            key={model.id}
            model={model}
            onChange={(what) =>
              what === "delete" && model.installed ? setDeleting(model) : void act(client?.changeVoiceModel(model.id, what))
            }
            onUse={() => save(does === "speak" ? { voice_speaker: model.id, voice_person: "" } : { voice_listener: model.id })}
          />
        ))}
    </ul>
  );
  const checked = Math.max(0, ...(voice?.engines.map((e) => e.checked) ?? [0]));
  return (
    <>
      <header className="topbar">
        <h1>Voice</h1>
        <span className="muted">Reads answers aloud and listens to you, all on this computer</span>
      </header>
      <div className="models-page">
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
        <section aria-labelledby="voices">
          <div className="field-row wrap">
            <h2 id="voices" className="grow">
              Voices
            </h2>
            {voice?.speaks && (
              <button type="button" className="btn small" onClick={onSettings}>
                Choose who speaks
              </button>
            )}
          </div>
          {lines("speak")}
        </section>
        <section aria-labelledby="listening">
          <h2 id="listening">Listening</h2>
          {lines("listen")}
        </section>

        <section className="engine-box" aria-label="Updates">
          <div className="engine-line">
            <span className="grow card-text">
              <span>Engines</span>
              <small>The first download of a model also gets its engine. They update like the engine for your language models.</small>
              <small role="status">
                {checking ? "Asking GitHub…" : checked ? `Last checked ${checkedAt(checked)}` : "Not checked yet"}
              </small>
            </span>
            <button type="button" className="btn" disabled={checking} onClick={check}>
              <RefreshCw size={14} /> Check for updates
            </button>
          </div>
        </section>
        {voice?.engines.map((engine) => (
          <EngineSection
            key={engine.name}
            engine={engine}
            voice={voice}
            onChange={(kind, what) => void act(client?.changeVoiceEngine({ engine: engine.name, kind, do: what }))}
            onOwn={(path) => {
              const others = Object.entries(programs).filter(([name]) => name !== engine.name);
              save({ voice_programs: Object.fromEntries(path ? [...others, [engine.name, path]] : others) });
            }}
          />
        ))}
      </div>
      {deleting && (
        <ConfirmDialog
          title={`Delete ${deleting.name}`}
          message={`This frees ${formatMegabytes(deleting.size)}. You can download it again at any time.`}
          confirmLabel="Delete"
          danger
          onConfirm={() => {
            void act(client?.changeVoiceModel(deleting.id, "delete"));
            setDeleting(null);
          }}
          onCancel={() => setDeleting(null)}
        />
      )}
    </>
  );
}
