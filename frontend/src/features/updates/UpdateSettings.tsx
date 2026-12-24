import { useEffect, useState } from "react";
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
    <div className="update-settings">
      {update && <p>This is version {update.current}.</p>}
      <div className="field-row">
        <button type="button" className="btn" disabled={asked === "now"} onClick={() => void look()}>
          Look for a new version
        </button>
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
      </div>
      {(asked === "answered" || updates.install) && <UpdateSteps updates={updates} />}
      <div className="field-row">
        <span className="grow" id="daily-updates">
          Look for new versions once a day
        </span>
        <button
          type="button"
          role="switch"
          aria-checked={daily}
          aria-labelledby="daily-updates"
          aria-describedby="daily-updates-hint"
          className={`switch ${daily ? "on" : ""}`}
          onClick={() => onDaily(!daily)}
        />
      </div>
      <p className="hint" id="daily-updates-hint">
        The app asks GitHub which version is newest. Nothing else is sent, only the question. It installs nothing by
        itself.
      </p>
    </div>
  );
}
