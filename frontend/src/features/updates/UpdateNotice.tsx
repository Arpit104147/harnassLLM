import { X } from "lucide-react";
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

/** One quiet line in the sidebar, when there is a newer version. */
export function UpdateNotice({ updates }: { updates: AppUpdates }) {
  const found = updates.notice;
  if (!found) return null;
  return (
    <div className="update-notice" role="status">
      <span>
        Version {found.latest} is available
        <br />
        <ReleaseLink url={found.url} />
      </span>
      <button type="button" className="ghost-btn" aria-label="Not now" title="Not now" onClick={updates.dismiss}>
        <X size={14} />
      </button>
    </div>
  );
}
