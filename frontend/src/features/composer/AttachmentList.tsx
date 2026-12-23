import { useEffect, useState } from "react";
import { FileText, Image as ImageIcon } from "lucide-react";
import type { Attachment } from "../../api/client";
import { fileSize } from "./fileFacts";

function Picture({
  item,
  load,
}: {
  item: Attachment;
  load: (item: Attachment) => Promise<Blob>;
}) {
  const [url, setUrl] = useState<string | null>(null);
  const [large, setLarge] = useState(false);
  useEffect(() => {
    let made = "";
    let mounted = true;
    void load(item)
      .then((blob) => {
        if (!mounted) return;
        made = URL.createObjectURL(blob);
        setUrl(made);
      })
      .catch(() => {});
    return () => {
      mounted = false;
      if (made) URL.revokeObjectURL(made);
    };
  }, [item, load]);
  if (!url) {
    return (
      <span className="file-chip">
        <ImageIcon size={14} />
        {item.name}
      </span>
    );
  }
  return (
    <button
      type="button"
      className={`picture ${large ? "large" : ""}`}
      title={large ? "Show smaller" : "Show larger"}
      onClick={() => setLarge((v) => !v)}
    >
      <img src={url} alt={item.name} />
    </button>
  );
}

/** Files that were sent with a message. */
export function AttachmentList({
  items,
  load,
}: {
  items: Attachment[];
  load: (item: Attachment) => Promise<Blob>;
}) {
  if (items.length === 0) return null;
  return (
    <div className="attachments">
      {items.map((item) =>
        item.kind === "image" ? (
          <Picture key={item.id} item={item} load={load} />
        ) : (
          <span key={item.id} className={`file-chip ${item.tokens ? "with-facts" : ""}`}>
            <FileText size={14} />
            {item.name}
            {!!item.tokens && (
              <span className="file-chip-facts">
                {[fileSize(item.pages ?? 0, item.tokens), item.use === "whole" ? "whole document" : item.use === "parts" ? "fitting pages" : ""]
                  .filter(Boolean)
                  .join(" · ")}
              </span>
            )}
          </span>
        ),
      )}
    </div>
  );
}
