import { useEffect, useState } from "react";
import { SettingRow } from "../settings/SettingRow";
import { ReleaseLink, UpdateSteps } from "./UpdateNotice";
import type { AppUpdates } from "./useAppUpdate";

/** The version in use, a button to look for a newer one, and the daily question. */
export function UpdateSettings({
  updates,
  daily,
  onDaily,
}: {
  updates: AppUpdates;
  daily: boolean;
  onDaily: (on: boolean) => void;
}) {
  const [asked, setAsked] = useState<"no" | "now" | "answered" | "failed">("no");
  const { update, read } = updates;

  // For the number of this version
  useEffect(() => {
    if (!update) void read();
  }, [update, read]);

  const look = async () => {
    setAsked("now");
    try {
      await updates.check();
      setAsked("answered");
    } catch {
      setAsked("failed");
    }
  };

  return (
    <>
      <div className="update-settings">
        <SettingRow name={update ? `Version ${update.current}` : "Version"}>
          <button type="button" className="btn" disabled={asked === "now"} onClick={() => void look()}>
            Look for a new version
          </button>
        </SettingRow>
        <span role="status">
          {asked === "now" && "Looking"}
          {asked === "failed" && "That did not work. Try again."}
          {asked === "answered" &&
            update &&
            (update.problem ||
              (update.newer ? (
                <>
                  Version {update.latest} is available. <ReleaseLink url={update.url} />
                </>
              ) : (
                "You have the newest version."
              )))}
        </span>
        {(asked === "answered" || updates.install) && <UpdateSteps updates={updates} />}
      </div>
      <SettingRow
        name="Look for new versions once a day"
        hint="Only asks GitHub for the newest version. Installs nothing by itself."
      >
        {(id, hintId) => (
          <button
            id={id}
            type="button"
            role="switch"
            aria-checked={daily}
            aria-describedby={hintId}
            className={`switch ${daily ? "on" : ""}`}
            onClick={() => onDaily(!daily)}
          />
        )}
      </SettingRow>
    </>
  );
}
