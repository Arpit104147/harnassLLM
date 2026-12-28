import { type RefObject, useEffect, useRef } from "react";
import { ExternalLink, X } from "lucide-react";
import { useFloating } from "../../components/useFloating";
import { markQuotes, spokenDay } from "./report";
import type { Research, ResearchSource as Source } from "../../api/client";

/** What a source number stands for: the page, the passage with the quoted words, and the link. */
export function SourcePanel({
  source,
  research,
  anchor,
  onClose,
}: {
  source: Source;
  research: Research;
  anchor: RefObject<HTMLElement | null>;
  /** `back` says that the focus should return to the number */
  onClose: (back: boolean) => void;
}) {
  const ref = useRef<HTMLDivElement | null>(null);
  const style = useFloating(anchor, ref, true, () => onClose(false));
  const quotes = research.parts.flatMap((p) => p.facts).filter((f) => f.source === source.n).map((f) => f.quote);

  useEffect(() => {
    ref.current?.focus({ preventScroll: true });
    const onPointer = (e: PointerEvent) => {
      const target = e.target as Node;
      if (!ref.current?.contains(target) && !anchor.current?.contains(target)) onClose(false);
    };
    document.addEventListener("pointerdown", onPointer);
    return () => document.removeEventListener("pointerdown", onPointer);
  }, [source.n]);

  return (
    <div
      ref={ref}
      className="source-panel"
      role="dialog"
      aria-label={`Source ${source.n}: ${source.title}`}
      tabIndex={-1}
      style={style}
      onKeyDown={(e) => {
        if (e.key !== "Escape") return;
        e.preventDefault(); // or it would also stop the research
        onClose(true);
      }}
    >
      <div className="source-panel-head">
        <span className="source-site">
          {source.n} · {source.site}
          {source.date && ` · ${spokenDay(source.date)}`}
        </span>
        <button type="button" className="ghost-btn" aria-label="Close the source" onClick={() => onClose(true)}>
          <X size={14} />
        </button>
      </div>
      <p className="source-title">{source.title}</p>
      {source.passages.map((passage, idx) => (
        <blockquote key={idx}>
          {markQuotes(passage, quotes).map((piece, n) =>
            piece.marked ? <mark key={n}>{piece.text}</mark> : <span key={n}>{piece.text}</span>,
          )}
        </blockquote>
      ))}
      {source.kind !== "file" && (
        <a className="source-link" href={source.url} target="_blank" rel="noreferrer">
          <ExternalLink size={13} />
          Open the page
        </a>
      )}
    </div>
  );
}
