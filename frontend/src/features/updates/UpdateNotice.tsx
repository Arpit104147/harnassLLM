import { X } from "lucide-react";
import { Dialog } from "../../components/Dialog";
import { CopyButton } from "../conversation/Markdown";
import { formatBytes } from "../models/parts";
import type { AppUpdates } from "./useAppUpdate";
import "./updates.css";

/** The page with the download. The packaged app opens it in the browser of the system */
export function ReleaseLink({ url }: { url: string }) {
  return (
    <a href={url} target="_blank" rel="noreferrer">
      See what's new
    </a>
  );
}

/** What comes after "there is a newer version": the button, the download, and what went wrong. */
export function UpdateSteps({ updates }: { updates: AppUpdates }) {
  const { update, install, inTheWay } = updates;
  const replacing = install?.state === "installing" || install?.state === "installed";
  if (!update?.can_install || !(update.newer || install?.state) || replacing) return null;
  if (install?.state === "downloading") {
    const share = install.size ? Math.floor((install.received / install.size) * 100) : 0;
    return (
      <div className="update-steps">
        <div
          className="progress-track"
          role="progressbar"
          aria-label="Download of the new version"
          aria-valuenow={share}
          aria-valuemin={0}
          aria-valuemax={100}
        >
          <div className="progress-fill" style={{ width: `${share}%` }} />
        </div>
        <div className="field-row">
          <span className="hint grow">
            {install.size ? `${formatBytes(install.received)} of ${formatBytes(install.size)}` : "Starting the download"}
          </span>
          <button type="button" className="btn small" onClick={updates.cancel}>
            Cancel
          </button>
        </div>
      </div>
    );
  }
  const ready = install?.state === "ready";
  return (
    <div className="update-steps">
      {install?.problem && (
        <p className="error-text" role="alert">
          {install.problem}
        </p>
      )}
      {install?.command && (
        <div className="update-command">
          <code>{install.command}</code>
          <CopyButton text={install.command} label="Copy the command" />
        </div>
      )}
      {ready && inTheWay && <p className="hint">{inTheWay} After that you can install it.</p>}
      <div>
        {ready ? (
          <button type="button" className="btn small primary" disabled={inTheWay !== null} onClick={updates.finish}>
            Install and restart
          </button>
        ) : (
          <button type="button" className="btn small primary" onClick={updates.start}>
            {install?.problem ? "Try again" : "Update now"}
          </button>
        )}
      </div>
    </div>
  );
}

/** A few quiet lines in the sidebar: there is a newer version, how far getting it is, or that it is here now. */
export function UpdateNotice({ updates }: { updates: AppUpdates }) {
  const { notice: found, install } = updates;
  if (!found) return null;
  const text = found.just_installed && !found.newer
    ? `This is version ${found.current} now`
    : install?.state === "ready"
      ? `Version ${install.version} is ready`
      : `Version ${found.latest} is available`;
  return (
    <section className="update-notice" aria-label="New version">
      <div className="update-line">
        <span role="status">
          {text}
          <br />
          <ReleaseLink url={found.url} />
        </span>
        {!install?.state && (
          <button
            type="button"
            className="ghost-btn"
            aria-label={found.newer ? "Not now" : "Close"}
            title={found.newer ? "Not now" : "Close"}
            onClick={updates.dismiss}
          >
            <X size={14} />
          </button>
        )}
      </div>
      <UpdateSteps updates={updates} />
    </section>
  );
}

/** Covers the app while it is replaced, so that nothing new is started. */
export function UpdateCover({ updates }: { updates: AppUpdates }) {
  const { install, stuck } = updates;
  if (install?.state !== "installing" && install?.state !== "installed") return null;
  const installed = install.state === "installed";
  return (
    <Dialog title="Update" size="small" hideTitle onClose={() => {}}>
      <div className="dialog-body update-cover" role="status">
        <h2>{installed ? `Version ${install.version} is installed` : `Installing version ${install.version}`}</h2>
        <p>
          {stuck
            ? "Please close the app and open it again."
            : installed || !install.asks_password
              ? "The app starts again in a moment."
              : "Type your password in the window that opens. Then the app starts again by itself."}
        </p>
      </div>
    </Dialog>
  );
}
