import { type Ref, type RefObject, useEffect, useImperativeHandle, useRef, useState } from "react";
import { ChevronDown, ChevronUp, X } from "lucide-react";
import type { CodeFieldApi } from "./CodeField";
import { offsetOfLine, smallestChange } from "./textOps";

export type Search = "find" | "replace" | "line";

export interface SearchBarApi {
  textChanged: () => void;
  /** Put the cursor into the first box again */
  focus: () => void;
}

const MAX_HITS = 10_000;

function hitsOf(text: string, query: string, matchCase: boolean): [number, number][] {
  if (!query) return [];
  const pattern = new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), matchCase ? "g" : "gi");
  const found: [number, number][] = [];
  for (const hit of text.matchAll(pattern)) {
    found.push([hit.index, hit.index + hit[0].length]);
    if (found.length >= MAX_HITS) break;
  }
  return found;
}

/** Find, replace and "go to a line" in the file in front. */
export function SearchBar({
  kind,
  field,
  initial,
  readOnly,
  onClose,
  apiRef,
}: {
  kind: Search;
  field: RefObject<CodeFieldApi | null>;
  initial: string;
  readOnly: boolean;
  onClose: () => void;
  apiRef?: Ref<SearchBarApi>;
}) {
  const [query, setQuery] = useState(initial);
  const [replacement, setReplacement] = useState("");
  const [matchCase, setMatchCase] = useState(false);
  const [hits, setHits] = useState<[number, number][]>([]);
  const [current, setCurrent] = useState(-1);
  const [line, setLine] = useState("");
  const [changes, setChanges] = useState(0);
  const first = useRef<HTMLInputElement | null>(null);

  const focus = () => {
    first.current?.focus();
    first.current?.select();
  };
  useEffect(focus, [kind]);
  useImperativeHandle(apiRef, () => ({ textChanged: () => setChanges((n) => n + 1), focus }));

  const searched = useRef("");
  useEffect(() => {
    const api = field.current;
    if (!api || kind === "line") return;
    const found = hitsOf(api.value(), query, matchCase);
    const from = api.selection()[0];
    const next = found.findIndex(([start]) => start >= from);
    const at = found.length ? Math.max(0, next) : -1;
    setHits(found);
    setCurrent(at);
    api.mark(found, at);
    // A new search moves to its first hit; typing in the file does not move away from the caret
    const key = `${query}\n${matchCase}`;
    if (searched.current !== key && at >= 0) api.select(...found[at]);
    searched.current = key;
  }, [query, matchCase, changes, kind]);

  useEffect(() => {
    const api = field.current;
    return () => api?.mark([], -1);
  }, [field]);

  const go = (step: number) => {
    if (!hits.length) return;
    const at = (current + step + hits.length) % hits.length;
    setCurrent(at);
    field.current?.select(...hits[at]);
    field.current?.mark(hits, at);
  };

  const replaceOne = () => {
    const hit = hits[current];
    const api = field.current;
    if (!hit || !api) return;
    api.replace(hit[0], hit[1], replacement);
    // The next search starts after what was put in
    api.select(hit[0] + replacement.length, hit[0] + replacement.length);
    searched.current = "";
  };

  const replaceAll = () => {
    const api = field.current;
    if (!api || !hits.length) return;
    const before = api.value();
    let after = "";
    let at = 0;
    for (const [start, end] of hitsOf(before, query, matchCase)) {
      after += before.slice(at, start) + replacement;
      at = end;
    }
    after += before.slice(at);
    // One step, so that one Ctrl+Z brings all of it back
    const change = smallestChange(before, after);
    api.replace(change.from, change.to, change.text);
  };

  const escape = (e: React.KeyboardEvent) => {
    if (e.key !== "Escape") return;
    e.preventDefault();
    e.stopPropagation();
    onClose();
  };

  if (kind === "line") {
    return (
      <form
        className="search-bar"
        onKeyDown={escape}
        onSubmit={(e) => {
          e.preventDefault();
          const api = field.current;
          if (api && Number(line) > 0) {
            const at = offsetOfLine(api.value(), Number(line));
            api.select(at, at);
          }
          onClose();
        }}
      >
        <div className="search-line">
          <input
            ref={first}
            className="input-line"
            inputMode="numeric"
            aria-label="Go to line"
            placeholder="Go to line"
            value={line}
            onChange={(e) => setLine(e.target.value.replace(/\D/g, ""))}
          />
          <button type="submit" className="btn">
            Go
          </button>
          <span className="grow" />
          <button type="button" className="ghost-btn" aria-label="Close the search" onClick={onClose}>
            <X size={15} />
          </button>
        </div>
      </form>
    );
  }

  return (
    <div className="search-bar" role="search" onKeyDown={escape}>
      <div className="search-line">
        <input
          ref={first}
          className="input-line"
          aria-label="Find"
          placeholder="Find"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key !== "Enter") return;
            e.preventDefault();
            go(e.shiftKey ? -1 : 1);
          }}
        />
        <span className="search-count" role="status">
          {query ? (hits.length ? `${current + 1} of ${hits.length.toLocaleString()}` : "No hits") : ""}
        </span>
        <button type="button" className="ghost-btn" aria-label="Previous hit" onClick={() => go(-1)}>
          <ChevronUp size={15} />
        </button>
        <button type="button" className="ghost-btn" aria-label="Next hit" onClick={() => go(1)}>
          <ChevronDown size={15} />
        </button>
        <button
          type="button"
          className="ghost-btn"
          aria-label="Match capital letters"
          title="Match capital letters"
          aria-pressed={matchCase}
          onClick={() => setMatchCase(!matchCase)}
        >
          Aa
        </button>
        <span className="grow" />
        <button type="button" className="ghost-btn" aria-label="Close the search" onClick={onClose}>
          <X size={15} />
        </button>
      </div>
      {kind === "replace" && !readOnly && (
        <div className="search-line">
          <input
            className="input-line"
            aria-label="Replace with"
            placeholder="Replace with"
            value={replacement}
            onChange={(e) => setReplacement(e.target.value)}
            onKeyDown={(e) => {
              if (e.key !== "Enter") return;
              e.preventDefault();
              replaceOne();
            }}
          />
          <button type="button" className="btn" disabled={!hits.length} onClick={replaceOne}>
            Replace
          </button>
          <button type="button" className="btn" disabled={!hits.length} onClick={replaceAll}>
            Replace all
          </button>
        </div>
      )}
    </div>
  );
}
