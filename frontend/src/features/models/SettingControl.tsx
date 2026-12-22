import { useEffect, useState } from "react";
import type { LibraryItem, LoadSettings } from "../../api/client";
import { SettingRow } from "./parts";
import type { Setting } from "./settingsTable";

/** Number that can also be left to the engine by emptying the field. */
function NumberControl({
  setting,
  model,
  value,
  onChange,
}: {
  setting: Extract<Setting, { kind: "number" }>;
  model: LibraryItem;
  value: number | string | null;
  onChange: (value: number | string | null) => void;
}) {
  const shown = typeof value === "number" ? String(value) : "";
  const [text, setText] = useState(shown);
  useEffect(() => setText(shown), [shown]);
  const max = setting.max?.(model);
  const empty = setting.key === "gpu_layers" ? "auto" : setting.key === "parallel" ? 1 : null;

  const finish = () => {
    const number = Number(text);
    if (!text.trim() || !Number.isFinite(number)) {
      setText("");
      onChange(empty);
      return;
    }
    const whole = setting.step && setting.step < 1 ? number : Math.round(number);
    onChange(Math.min(max ?? Infinity, Math.max(setting.min, whole)));
  };
  return (
    <span className="number-control">
      <input
        type="number"
        className="input-line"
        min={setting.min}
        max={max}
        step={setting.step ?? 1}
        placeholder={typeof setting.auto === "string" ? setting.auto : setting.auto(model)}
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          // The arrows and the slider take effect at once, typing when it is finished
          const number = Number(e.target.value);
          const typing = (e.nativeEvent as InputEvent).inputType !== undefined;
          if (!typing && e.target.value && number >= setting.min && number <= (max ?? Infinity)) {
            onChange(number);
          }
        }}
        onBlur={finish}
        onKeyDown={(e) => e.key === "Enter" && finish()}
      />
      {setting.unit && <span className="muted">{setting.unit}</span>}
    </span>
  );
}

export function SettingControl({
  setting,
  model,
  settings,
  standard,
  engines,
  onChange,
}: {
  setting: Setting;
  model: LibraryItem;
  settings: LoadSettings;
  standard: LoadSettings;
  /** Choices for the engine, which differ from computer to computer */
  engines: [string, string][];
  onChange: (patch: Partial<LoadSettings>) => void;
}) {
  const value = settings[setting.key] as string | number | boolean | null;
  const set = (next: unknown) => onChange({ [setting.key]: next } as Partial<LoadSettings>);
  const changed = value !== standard[setting.key];
  const { label, hint } = setting;

  if (setting.kind === "choice") {
    const options = setting.key === "engine" ? [...setting.options, ...engines] : setting.options;
    return (
      <SettingRow label={label} hint={hint} changed={changed}>
        <select
          className="input-line"
          value={String(value)}
          onChange={(e) => set(options.find(([v]) => String(v) === e.target.value)?.[0] ?? null)}
        >
          {options.map(([v, words]) => (
            <option key={String(v)} value={String(v)}>
              {words}
            </option>
          ))}
        </select>
      </SettingRow>
    );
  }
  return (
    <SettingRow label={label} hint={hint} changed={changed}>
      {setting.kind === "number" ? (
        <NumberControl
          setting={setting}
          model={model}
          value={value as number | string | null}
          onChange={set}
        />
      ) : (
        <input
          type="text"
          className="input-line"
          placeholder={setting.placeholder?.(model)}
          value={String(value ?? "")}
          onChange={(e) => set(e.target.value)}
        />
      )}
    </SettingRow>
  );
}
