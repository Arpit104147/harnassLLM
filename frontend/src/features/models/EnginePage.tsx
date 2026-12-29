import { type ReactNode, useState } from "react";
import { Check, ChevronDown, Cpu, Download, MoreVertical, RefreshCw } from "lucide-react";
import type { EngineOverview, EnginesResponse, OfficialEngines, OfficialRow } from "../../api/client";
import { Choice, useMenu } from "../../components/Menu";
import { emptied } from "../../utils/typedOn";
import { formatAge, formatBytes } from "./parts";

type Engine = EnginesResponse["engines"][number];
type Channel = OfficialEngines["channel"];
type Progress = EngineOverview["download"] | null;

const CHANNELS: [Channel, string, string][] = [
  ["stable", "Stable", "Releases that llama.cpp gives a version number. Best for most people."],
  ["nightly", "Newest build", "Built several times a day. New models work sooner, but it may have faults."],
];

/** When GitHub was asked last, in words. */
export function checkedAt(seconds: number): string {
  const ago = Date.now() / 1000 - seconds;
  if (ago < 90) return "just now";
  return ago < 3600 ? `${Math.round(ago / 60)} minutes ago` : formatAge(new Date(seconds * 1000).toISOString());
}

function Version({ children }: { children: ReactNode }) {
  return children ? <span className="tag version">{children}</span> : null;
}

/** The engine that models without one of their own are loaded with. */
function EngineMenu({ engines, onChoose }: { engines: EnginesResponse; onChoose: (path: string) => void }) {
  const { open, setOpen, close, rootRef, buttonRef, onKeyDown } = useMenu();
  const { chosen } = engines;
  const list = engines.engines;
  const used = list.find((e) => e.path === engines.active);
  const best = list.find((e) => e.path === engines.best);
  const choose = (path: string) => {
    onChoose(path);
    close();
  };
  const label = (engine: Engine) => (
    <span className="engine-label">
      {engine.name} <Version>{engine.release}</Version>
    </span>
  );
  return (
    <div className="engine-menu" ref={rootRef} onKeyDown={onKeyDown}>
      <button
        ref={buttonRef}
        type="button"
        className="btn"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`Engine in use: ${used ? `${used.name} ${used.release}` : "none"}`}
        onClick={() => (open ? close() : setOpen(true))}
      >
        {used ? label(used) : "No engine"}
        <ChevronDown size={14} />
      </button>
      {open && (
        <div className="menu" role="menu" aria-label="Engine in use">
          <Choice checked={!chosen} tall onChoose={() => choose("")}>
            The best one for this computer
            <small>{best ? `Now ${best.name} ${best.release}` : "There is no engine yet"}</small>
          </Choice>
          <div className="menu-line" role="separator" />
          {list.map((engine) => (
            <Choice
              key={engine.path}
              checked={engine.path === chosen}
              tall
              disabled={Boolean(engine.problem)}
              onChoose={() => choose(engine.path)}
            >
              {label(engine)}
              {engine.source === "custom" && <small className="path">{engine.path}</small>}
              {engine.problem && <small>{engine.problem}</small>}
            </Choice>
          ))}
        </div>
      )}
    </div>
  );
}

function RowMenu({
  row,
  onBack,
  onRemove,
}: {
  row: OfficialRow;
  onBack: () => void;
  onRemove: () => void;
}) {
  const { open, setOpen, close, rootRef, buttonRef, onKeyDown } = useMenu();
  const item = (text: string, act: () => void) => (
    <button
      type="button"
      role="menuitem"
      className="menu-item"
      onClick={() => {
        close();
        act();
      }}
    >
      {text}
    </button>
  );
  return (
    <div className="engine-menu" ref={rootRef} onKeyDown={onKeyDown}>
      <button
        ref={buttonRef}
        type="button"
        className="ghost-btn"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`More for ${row.name}`}
        onClick={() => (open ? close() : setOpen(true))}
      >
        <MoreVertical size={15} />
      </button>
      {open && (
        <div className="menu" role="menu" aria-label={row.name}>
          {row.previous && item(`Go back to ${row.previous}`, onBack)}
          {item("Remove", onRemove)}
        </div>
      )}
    </div>
  );
}

/** One official build with what can be done with it. */
export function BuildRow({
  row,
  latest,
  download,
  onDownload,
  onBack,
  onRemove,
}: {
  row: OfficialRow;
  latest: string;
  download: Progress;
  onDownload: () => void;
  onBack: () => void;
  onRemove: () => void;
}) {
  const mine = download?.build === row.id;
  const loading = mine && download.running;
  const percent = loading && download.size ? Math.round((download.received / download.size) * 100) : 0;
  const size = row.size_bytes ? formatBytes(row.size_bytes) : "";
  const busy = download?.running ?? false;
  let action: ReactNode = null;
  if (loading) {
    action = <span className="muted">{percent}%</span>;
  } else if (row.update) {
    action = (
      <button
        type="button"
        className="btn primary"
        disabled={busy || Boolean(row.why_not)}
        aria-label={`Update ${row.name} to ${latest}`}
        onClick={onDownload}
      >
        Update
      </button>
    );
  } else if (row.installed) {
    action = (
      <span className="latest">
        <Check size={14} /> Latest version
      </span>
    );
  } else if (size && !row.why_not) {
    action = (
      <button
        type="button"
        className="btn"
        disabled={busy}
        aria-label={`Download ${size}, ${row.name}`}
        onClick={onDownload}
      >
        <Download size={14} /> Download {size}
      </button>
    );
  }
  return (
    <li className={row.why_not ? "unfit" : ""} aria-label={row.name}>
      <div className="card-text">
        <span className="engine-label">
          <Cpu size={14} />
          <strong>{row.name}</strong>
          <Version>{row.installed || (size && latest)}</Version>
          {row.recommended && <span className="tag accent">Recommended</span>}
        </span>
        <small>{row.about}</small>
        {row.why_not && <small>{row.why_not}</small>}
        {row.update && (
          <small>
            {latest} is out, {size}.
          </small>
        )}
        {mine && !download.running && download.error && (
          <small className="error-text" role="alert">
            {download.error}
          </small>
        )}
        {loading && (
          <span
            className="progress-track"
            role="progressbar"
            aria-label={`Downloading ${row.name}`}
            aria-valuenow={percent}
            aria-valuemin={0}
            aria-valuemax={100}
          >
            <span className="progress-fill" style={{ width: `${percent}%` }} />
          </span>
        )}
      </div>
      {action}
      <span className="row-menu">
        {row.installed && <RowMenu row={row} onBack={onBack} onRemove={onRemove} />}
      </span>
    </li>
  );
}

/** Which copy of llama.cpp runs the models. */
export function EnginePage({
  engines,
  official,
  checking,
  custom,
  autoUpdate,
  download,
  onChoose,
  onChangeCustom,
  onDownload,
  onBack,
  onRemove,
  onCheck,
  onChannel,
  onAutoUpdate,
}: {
  engines: EnginesResponse | null;
  official: OfficialEngines | null;
  checking: boolean;
  custom: string[];
  autoUpdate: boolean;
  download: Progress;
  onChoose: (path: string) => void;
  onChangeCustom: (paths: string[]) => Promise<void>;
  onDownload: (build: string) => void;
  onBack: (build: string) => void;
  onRemove: (build: string) => void;
  onCheck: () => void;
  onChannel: (channel: Channel) => void;
  onAutoUpdate: (on: boolean) => void;
}) {
  const [path, setPath] = useState("");
  const [all, setAll] = useState(false);
  const list = engines?.engines ?? [];
  const rows = (official?.builds ?? []).filter((r) => all || !r.why_not || r.installed);
  const channel = official?.channel ?? "stable";
  // A download can fail before it knows which row it is for
  const failed = !download?.running && download?.error && !rows.some((r) => r.id === download.build);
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
        <section className="engine-box" aria-label="Engine in use">
          <div className="engine-line">
            <span className="grow">Engine in use</span>
            {engines && <EngineMenu engines={engines} onChoose={onChoose} />}
          </div>
          <div className="engine-line">
            <span className="grow card-text">
              <span id="auto-update">Update by itself</span>
              <small>The app then asks GitHub once a day.</small>
              {official?.auto_problem && <small className="error-text">{official.auto_problem}</small>}
            </span>
            <button
              type="button"
              role="switch"
              aria-checked={autoUpdate}
              aria-labelledby="auto-update"
              className={`switch ${autoUpdate ? "on" : ""}`}
              onClick={() => onAutoUpdate(!autoUpdate)}
            />
          </div>
        </section>

        <section className="engine-box" aria-label="Updates">
          <div className="engine-line">
            <span className="grow card-text">
              <span>Updates</span>
              <small role="status">
                {checking
                  ? "Asking GitHub…"
                  : official?.checked
                    ? `Last checked ${checkedAt(official.checked)}`
                    : "Not checked yet"}
              </small>
              {official?.problem && !checking && (
                <small className="error-text">
                  {official.problem}
                  {official.checked ? " The list shows what was known then." : ""}
                </small>
              )}
            </span>
            <button type="button" className="btn" disabled={checking} onClick={onCheck}>
              <RefreshCw size={14} /> Check for updates
            </button>
          </div>
          <div className="engine-line">
            <span className="grow card-text">
              <small>{CHANNELS.find(([id]) => id === channel)?.[2]}</small>
            </span>
            <div className="mode-switch" role="radiogroup" aria-label="Which builds">
              {CHANNELS.map(([id, name]) => (
                <button key={id} type="button" role="radio" aria-checked={channel === id} onClick={() => onChannel(id)}>
                  {name}
                </button>
              ))}
            </div>
          </div>
        </section>

        {official && (
          <>
            <section className="engine-box" aria-label="This computer">
              <div className="engine-line">
                <span className="grow card-text">
                  <span>This computer</span>
                  <small>{official.hardware}</small>
                  <small>{official.reason}</small>
                  {official.hint && <small>{official.hint}</small>}
                </span>
              </div>
            </section>

            <section aria-labelledby="official-builds">
              <div className="field-row wrap">
                <h2 id="official-builds" className="grow">
                  Official builds{official.version && <span className="muted"> · llama.cpp {official.version}</span>}
                </h2>
                <div className="mode-switch" role="radiogroup" aria-label="Show">
                  {[false, true].map((every) => (
                    <button
                      key={String(every)}
                      type="button"
                      role="radio"
                      aria-checked={all === every}
                      onClick={() => setAll(every)}
                    >
                      {every ? "All" : "Fits this computer"}
                    </button>
                  ))}
                </div>
              </div>
              {failed && (
                <p className="error-text" role="alert">
                  {download.error}
                </p>
              )}
              <ul className="engine-rows">
                {rows.map((row) => (
                  <BuildRow
                    key={row.id}
                    row={row}
                    latest={official.build}
                    download={download}
                    onDownload={() => onDownload(row.id)}
                    onBack={() => onBack(row.id)}
                    onRemove={() => onRemove(row.id)}
                  />
                ))}
              </ul>
            </section>
          </>
        )}

        <form
          className="card"
          onSubmit={(e) => {
            e.preventDefault();
            void onChangeCustom([...custom, path.trim()]).then(() => setPath(emptied(path)));
          }}
        >
          <Cpu size={18} />
          <div className="card-text">
            <label className="card-text">
              <strong>Your own llama-server</strong>
              <input
                className="input-line mono"
                placeholder="/home/you/llama.cpp/build/bin/llama-server"
                value={path}
                onChange={(e) => setPath(e.target.value)}
              />
            </label>
            {custom.map((own) => (
              <span key={own} className="field-row">
                <small className="path grow">{own}</small>
                <button
                  type="button"
                  className="btn small"
                  aria-label={`Remove ${own}`}
                  onClick={() => void onChangeCustom(custom.filter((p) => p !== own))}
                >
                  Remove
                </button>
              </span>
            ))}
          </div>
          <button type="submit" className="btn" disabled={!path.trim()}>
            Add
          </button>
        </form>
      </div>
    </>
  );
}
