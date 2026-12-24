import { useEffect, useState } from "react";
import type { HarnassClient, ReadChats } from "../../api/client";
import { even, SliderSetting, Switch } from "../models/load/controls";
import { formatBytes } from "../models/parts";
import { SettingRow } from "./SettingRow";

const STANDARD_GB = 4;
const MOST_GB = 100;

/** Whether the engine keeps what it has read on the disk, how much room that takes, and deleting it. */
export function ReadChatsSettings({
  client,
  on,
  gb,
  saved,
  onChange,
  onEnginePage,
}: {
  client: HarnassClient | null;
  on: boolean;
  gb: number;
  /** What is saved, so that the limit is asked for again after saving */
  saved: string;
  onChange: (patch: { keep_read_chats?: boolean; keep_read_chats_gb?: number }) => void;
  onEnginePage: () => void;
}) {
  const [state, setState] = useState<ReadChats | null>(null);
  const [failed, setFailed] = useState(false);

  const ask = (request: Promise<ReadChats>) =>
    request.then(
      (answer) => {
        setState(answer);
        setFailed(false);
      },
      () => setFailed(true),
    );
  useEffect(() => {
    if (client) void ask(client.readChats());
  }, [client, saved]);

  return (
    <>
      <SettingRow
        name="Keep read chats on the disk"
        hint="The text of your chats, on this computer. Counts from the next model load."
      >
        <Switch label="Keep read chats on the disk" on={on} onChange={(next) => onChange({ keep_read_chats: next })} />
      </SettingRow>
      {state && !state.engine_can && (
        <p className="hint warn-text">
          The engine in use cannot do this. You can get a newer one on the{" "}
          <button type="button" className="text-link" onClick={onEnginePage}>
            Engine page
          </button>
          .
        </p>
      )}
      {on && state?.engine_can && state.problem && <p className="hint warn-text">{state.problem}</p>}
      <div className="load-rows narrow">
        <SliderSetting
          label="At most, in GB"
          value={gb}
          knob={gb}
          min={1}
          max={MOST_GB}
          scale={even(1, MOST_GB)}
          unit=" GB"
          row={{
            setting: "keep_read_chats_gb",
            changed: gb !== STANDARD_GB,
            onReset: () => onChange({ keep_read_chats_gb: STANDARD_GB }),
          }}
          onChange={(size) => size !== null && onChange({ keep_read_chats_gb: size })}
        />
      </div>
      {state && (
        <div className="setting-row">
          <span role="status">
            In use now: {formatBytes(state.used_bytes)}
            {on && state.engine_can && state.limit_bytes > 0 && ` of at most ${formatBytes(state.limit_bytes)}`}
          </span>
          <button
            type="button"
            className="btn"
            disabled={!client || state.used_bytes === 0}
            onClick={() => client && void ask(client.deleteReadChats())}
          >
            Delete all
          </button>
        </div>
      )}
      {failed && <p className="hint error-text">That did not work. Try again.</p>}
    </>
  );
}
