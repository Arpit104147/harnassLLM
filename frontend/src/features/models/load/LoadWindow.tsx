import { useEffect, useRef, useState } from "react";
import { ArrowLeft } from "lucide-react";
import type { HarnassClient, LibraryItem, MemoryEstimate } from "../../../api/client";
import { Dialog } from "../../../components/Dialog";
import { formatBytes } from "../parts";
import { type ModelDraft, useLibrary, useModelDraft } from "../useModels";
import { Switch } from "./controls";
import { LoadRows } from "./LoadRows";
import { TemplateEditor } from "./TemplateEditor";
import { useStored } from "./useStored";

/** The engines and helper models a model can be given. */
export function choicesFor(
  modelId: string,
  models: LibraryItem[],
  engines: { path: string; name: string; release?: string; problem?: string }[],
) {
  return {
    engines: engines
      .filter((e) => !e.problem)
      .map((e): [string, string] => [e.path, [e.name, e.release].filter(Boolean).join(" ")]),
    helpers: models
      .filter((m) => m.id !== modelId && (m.kind === "drafter" || m.kind === "chat") && !m.problem)
      .map((m): [string, string] => [m.id, m.name]),
  };
}

/** The memory the model would need. The numbers of before stay, paler, until new ones are there. */
function Memory({ draft, memory, mapped }: { draft: ModelDraft | null; memory: MemoryEstimate | null; mapped: boolean }) {
  const problem = draft?.plan.problem || draft?.memoryError;
  const tooBig = Boolean(memory && (!memory.fits || (draft && draft.model.size_bytes > memory.available)));
  const gb = (bytes: number | undefined) => (bytes === undefined ? "…" : formatBytes(bytes));
  return (
    <div className={`lw-memory ${tooBig && !mapped ? "over" : ""}`}>
      <div className={`lw-line ${draft?.stale && memory ? "stale" : ""}`}>
        <span className="lw-name">Estimated Memory Usage</span>
        <span className="grow" />
        {memory && <span className="lw-free">{formatBytes(memory.available)} free</span>}
        <strong>GPU</strong>
        <span className="lw-amount" data-testid="memory-gpu">{gb(memory?.gpu)}</span>
        <strong>Total</strong>
        <span className="lw-amount" data-testid="memory-total">{gb(memory?.total)}</span>
      </div>
      {problem ? (
        <p className="error-text" role="alert">
          {problem}
        </p>
      ) : tooBig ? (
        <p className={mapped ? "hint" : "error-text"} role="status">
          {mapped
            ? "Bigger than the free memory. It is read from the disk while it answers, which is slow."
            : "This does not fit into the free memory. Memory-map (mmap) under Model Load Mode reads it from the disk, or choose a smaller context."}
        </p>
      ) : null}
    </div>
  );
}

/** The window to load one model with settings for this time, or to remember. */
export function LoadWindow({
  client,
  modelId,
  name,
  known = null,
  tuning = false,
  onClose,
  onLoaded,
}: {
  client: HarnassClient;
  modelId: string;
  /** Shown at once, before the facts about the model are there */
  name: string;
  known?: LibraryItem | null;
  /** The search for the fastest settings is running, so nothing can be loaded */
  tuning?: boolean;
  onClose: () => void;
  /** The engine started to load the model */
  onLoaded: () => void;
}) {
  const { library, engines, error: libraryError } = useLibrary(client);
  const model = library?.models.find((m) => m.id === modelId) ?? known;
  const { draft, error } = useModelDraft(client, model, { remember: false });
  const [advanced, setAdvanced] = useStored("load_advanced");
  // Ticked at first, as the app has always remembered; not while the model runs with something else
  const [chosen, setRemember] = useState<boolean | null>(null);
  const [template, setTemplate] = useState(false);
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState("");
  const [memory, setMemory] = useState<MemoryEstimate | null>(null);
  useEffect(() => {
    if (draft?.memory) setMemory(draft.memory);
  }, [draft?.memory]);

  const running = draft?.plan.in_use;
  const remember = chosen ?? (!running || JSON.stringify(running) === JSON.stringify(draft?.saved.load));
  const load = draft?.settings.load;
  const mapped = load?.load_mode === "mmap";
  // The engine refuses a model whose file alone is larger than the free memory
  const tooBig = Boolean(memory && (!memory.fits || (draft && draft.model.size_bytes > memory.available)));
  const anyway = !mapped && (tooBig || Boolean(refused));
  const ready = Boolean(draft && !draft.plan.problem && !busy && !tuning);
  const differs = draft && JSON.stringify(draft.settings.load) !== JSON.stringify(draft.plan.standard.load);

  const submit = async () => {
    if (!draft || !ready) return;
    setBusy(true);
    const { settings, saved } = draft;
    const force = mapped || tooBig || Boolean(refused);
    try {
      if (remember) {
        await client.saveModelSettings(modelId, { load: settings.load, answer: saved.answer });
        await client.loadIntoEngine(modelId, force);
      } else {
        await client.loadIntoEngine(modelId, force, settings.load);
      }
      onLoaded();
    } catch (err) {
      setBusy(false);
      setRefused(err instanceof Error ? err.message : String(err));
    }
  };
  // Ctrl + Enter loads from anywhere in the window, after the field in use has taken its value
  const latest = useRef(submit);
  latest.current = submit;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Enter" || !(e.ctrlKey || e.metaKey)) return;
      e.preventDefault();
      (document.activeElement as HTMLElement | null)?.blur?.();
      window.setTimeout(() => void latest.current());
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, []);

  const back = () => (template ? setTemplate(false) : onClose());
  const choices = choicesFor(modelId, library?.models ?? [], engines?.engines ?? []);

  return (
    <Dialog title={`Load ${name}`} size="load" hideTitle onClose={back}>
      <header className="lw-head">
        <button type="button" className="ghost-btn" aria-label="Back" onClick={back}>
          <ArrowLeft size={18} />
        </button>
        <h2>{template ? "Chat Template" : name}</h2>
      </header>
      <Memory draft={draft} memory={memory} mapped={mapped} />
      <div className="lw-scroll">
        {(error || libraryError || refused) && (
          <p className="error-text lw-error" role="alert">
            {error || libraryError || refused}
          </p>
        )}
        {!draft ? (
          !error && <p className="hint lw-error">Reading the settings…</p>
        ) : template ? (
          <TemplateEditor
            own={draft.settings.load.chat_template}
            onRead={() => client.chatTemplate(modelId)}
            onUse={(text) => {
              draft.change({ chat_template: text });
              setTemplate(false);
            }}
          />
        ) : (
          <div className="load-rows">
            <LoadRows
              model={draft.model}
              load={draft.settings.load}
              standard={draft.plan.standard.load}
              plan={draft.plan}
              advanced={advanced}
              engines={choices.engines}
              helpers={choices.helpers}
              onChange={(patch) => {
                setRefused("");
                draft.change(patch);
              }}
              onTemplate={() => setTemplate(true)}
              onReadArguments={(text) => client.readArguments(modelId, text)}
            />
          </div>
        )}
      </div>
      <footer className="lw-foot">
        <div className="lw-choices">
          <label>
            <input type="checkbox" className="ui-checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} />
            <span>
              Remember settings for <span className="lw-pill">{name}</span>
            </span>
          </label>
          <div>
            <Switch label="Show advanced settings" on={advanced} onChange={setAdvanced} />
            <span onClick={() => setAdvanced(!advanced)}>Show advanced settings</span>
            {differs && (
              <button type="button" className="text-link" onClick={() => draft.change(draft.plan.standard.load)}>
                Back to standard
              </button>
            )}
          </div>
        </div>
        <button type="button" className="btn lw-cancel" onClick={onClose}>
          Cancel
        </button>
        <button type="button" className="btn primary lw-load" disabled={!ready} onClick={() => void submit()}>
          {anyway ? "Load anyway" : "Load Model"}
          <small aria-hidden="true">Ctrl + Enter</small>
        </button>
      </footer>
    </Dialog>
  );
}
