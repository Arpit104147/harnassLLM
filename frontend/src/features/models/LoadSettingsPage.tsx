import { useState } from "react";
import { ArrowLeft } from "lucide-react";
import type { ArgumentOverride } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { ArgumentList } from "./ArgumentList";
import { formatBytes, SettingRow } from "./parts";
import { SettingControl } from "./SettingControl";
import { groupsFor } from "./settingsTable";
import type { ModelDraft } from "./useModels";

const NEEDS_HELPER = new Set(["dspark", "dflash", "draft"]);

/** Every load setting of a model on one page. */
export function LoadSettingsPage({
  draft,
  engines,
  helpers,
  loaded,
  onBack,
  onLoad,
  onReadArguments,
  onReadTemplate,
}: {
  draft: ModelDraft;
  engines: [string, string][];
  /** Models that could guess ahead for this one */
  helpers: [string, string][];
  loaded: boolean;
  onBack: () => void;
  onLoad: () => void;
  onReadArguments: (text: string) => Promise<ArgumentOverride[]>;
  /** The template in the model file */
  onReadTemplate: () => Promise<string>;
}) {
  const { model, settings, plan, memory } = draft;
  const [template, setTemplate] = useState<string | null>(null);
  const load = settings.load;
  const change = (patch: Partial<typeof load>) =>
    draft.change({ ...settings, load: { ...load, ...patch } });

  return (
    <>
      <header className="topbar">
        <button type="button" className="ghost-btn" aria-label="Back to the library" onClick={onBack}>
          <ArrowLeft size={16} />
        </button>
        <h1>Load settings</h1>
        <span className="muted">{model.name}</span>
        <span className="grow" />
        {memory && !plan.problem && (
          <span className={memory.fits ? "muted" : "error-text"}>
            {formatBytes(memory.total)} needed, {formatBytes(memory.available)} free
          </span>
        )}
        <button type="button" className="btn" onClick={draft.reset}>
          Back to standard
        </button>
        {draft.changed && (
          <button type="button" className="btn" onClick={() => void draft.save()}>
            Save
          </button>
        )}
        <button type="button" className="btn primary" disabled={Boolean(plan.problem)} onClick={onLoad}>
          {memory?.fits === false ? "Load anyway" : loaded ? "Load again" : "Load model"}
        </button>
      </header>
      {(plan.problem || draft.memoryError) && (
        <div className="banner" role="alert">
          <span>{plan.problem || draft.memoryError}</span>
        </div>
      )}
      {/* The columns sit inside what scrolls: with a height of their own they would spill to the side */}
      <div className="settings-scroll">
        <div className="settings-columns">
          {groupsFor(model).map((group) => (
            <section key={group.title} className="setting-group" aria-label={group.title}>
              <h3>{group.title}</h3>
              {group.settings.map((setting) => (
                <SettingControl
                  key={setting.key}
                  setting={setting}
                  model={model}
                  settings={load}
                  standard={plan.standard.load}
                  engines={engines}
                  onChange={change}
                />
              ))}
              {group.title === "Speed" && NEEDS_HELPER.has(load.speculation) && (
                <SettingRow label="Helper model" hint="Must fit the main model and be much smaller.">
                  <select
                    className="input-line"
                    value={load.draft_model}
                    onChange={(e) => change({ draft_model: e.target.value })}
                  >
                    <option value="">Choose one</option>
                    {helpers.map(([id, name]) => (
                      <option key={id} value={id}>
                        {name}
                      </option>
                    ))}
                  </select>
                </SettingRow>
              )}
              {group.title === "Thinking and more" && (
                <SettingRow label="Chat template" changed={Boolean(load.chat_template)} button>
                  <button
                    type="button"
                    className="btn small"
                    onClick={() => {
                      if (load.chat_template) setTemplate(load.chat_template);
                      else void onReadTemplate().then(setTemplate);
                    }}
                  >
                    View or change
                  </button>
                </SettingRow>
              )}
            </section>
          ))}
          <ArgumentList draft={draft} onRead={onReadArguments} />
        </div>
      </div>
      {template !== null && (
        <Dialog title="Chat template" size="large" onClose={() => setTemplate(null)}>
          <div className="template-window">
            <p className="hint">
              How messages are put together for the model. A mistake here makes answers bad or
              impossible, so change it only if you know what you need.
            </p>
            <textarea
              className="input-line mono"
              aria-label="Chat template"
              spellCheck={false}
              value={template}
              onChange={(e) => setTemplate(e.target.value)}
            />
          </div>
          <footer className="dialog-foot">
            {load.chat_template && (
              <button
                type="button"
                className="btn"
                onClick={() => {
                  change({ chat_template: "" });
                  setTemplate(null);
                }}
              >
                Use the one in the file
              </button>
            )}
            <span className="grow" />
            <button
              type="button"
              className="btn primary"
              onClick={() => {
                change({ chat_template: template });
                setTemplate(null);
              }}
            >
              Use this template
            </button>
          </footer>
        </Dialog>
      )}
    </>
  );
}
