import { type KeyboardEvent, type ReactNode, useRef } from "react";
import { ArrowDownToLine, Heart, Search, X } from "lucide-react";
import type { FoundModel, HarnassClient } from "../../api/client";
import { Abilities, formatAge } from "./parts";
import { SearchDetails } from "./SearchDetails";
import type { Downloads, ModelSearch } from "./useModelSearch";

const COUNT = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });
const plural = (count: number, one: string, many: string) => `${count} ${count === 1 ? one : many}`;

function ResultRow({
  model,
  likes,
  current,
  onChoose,
}: {
  model: FoundModel;
  /** Show likes in place of downloads, because the list is sorted by them */
  likes: boolean;
  current: boolean;
  onChoose: () => void;
}) {
  const Icon = likes ? Heart : ArrowDownToLine;
  const count = likes ? model.likes : model.downloads;
  return (
    <li>
      <button
        type="button"
        className="result"
        aria-current={current ? "true" : undefined}
        title={model.repo}
        onClick={onChoose}
      >
        <span className="result-line">
          <strong>{model.name}</strong>
          <Abilities model={model} />
        </span>
        <span className="result-line">
          <span className="result-by">{model.publisher}</span>
          <span className="result-count" title={`${count.toLocaleString("en")} ${likes ? "likes" : "downloads"}`}>
            <Icon size={12} aria-label={likes ? "Likes" : "Downloads"} role="img" />
            {COUNT.format(count)}
          </span>
          <span>{formatAge(model.updated_at)}</span>
        </span>
      </button>
    </li>
  );
}

/** Look for models on Hugging Face, read about them, and download one. */
export function SearchPage({
  client,
  search,
  downloads,
  downloadsButton,
}: {
  client: HarnassClient;
  search: ModelSearch;
  downloads: Downloads;
  downloadsButton: ReactNode;
}) {
  const { query, found, error, busy, chosen } = search;
  const pageRef = useRef<HTMLDivElement | null>(null);
  const models = found?.models ?? [];
  // With room for both sides, the first model is there to read right away
  const shown = models.find((m) => m.repo === chosen) ?? models[0];

  /** The arrow keys go through the results, starting from the search box. */
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    const rows = [...(pageRef.current?.querySelectorAll<HTMLElement>(".result") ?? [])];
    const at = rows.indexOf(document.activeElement as HTMLElement);
    const next = e.key === "ArrowDown" ? at + 1 : at - 1;
    if (next < 0) pageRef.current?.querySelector("input")?.focus();
    else rows[next]?.focus();
    e.preventDefault();
  };

  return (
    <>
      <header className="topbar">
        <h1>Find models</h1>
        <span className="muted search-privacy">Your search goes to Hugging Face, without an account.</span>
        <span className="grow" />
        {downloadsButton}
      </header>
      <div className={`search-page ${chosen ? "has-choice" : ""}`} ref={pageRef}>
        <div className="search-columns">
          <div className="results" onKeyDown={onKeyDown}>
            <label className="search-box">
              <Search size={15} />
              <input
                type="search"
                placeholder="Search by name or author"
                aria-label="Search models by name or author"
                value={query.words}
                onChange={(e) => search.change({ words: e.target.value })}
              />
              {query.words && (
                <button type="button" aria-label="Clear search" onClick={() => search.change({ words: "" })}>
                  <X size={14} />
                </button>
              )}
            </label>
            <div className="results-head" role="status">
              {busy ? (
                <>
                  <span className="spinner" /> Searching…
                </>
              ) : (
                found && (query.words.trim() ? `Results for “${query.words.trim()}”` : "Popular right now")
              )}
            </div>
            {error && (
              <div className="results-note" role="alert">
                <p className="error-text">{error}</p>
                <button type="button" className="btn small" onClick={search.retry}>
                  Try again
                </button>
              </div>
            )}
            {models.length > 0 && (
              <ul className="results-list" aria-label="Models">
                {models.map((m) => (
                  <ResultRow
                    key={m.repo}
                    model={m}
                    likes={query.sort === "likes"}
                    current={m.repo === shown?.repo}
                    onChoose={() => search.choose(m.repo)}
                  />
                ))}
              </ul>
            )}
            {found && !error && (
              <div className="results-note">
                {models.length === 0 && !busy && <p>No model found{query.fits && " that fits"}.</p>}
                {found.next && (
                  <button type="button" className="btn small" disabled={busy} onClick={() => void search.more()}>
                    Show more
                  </button>
                )}
                {query.fits && found.too_big > 0 && (
                  <p className="hint">
                    {plural(found.too_big, "model is", "models are")} hidden: too large, or of unknown size.{" "}
                    <button type="button" className="text-link" onClick={() => search.change({ fits: false })}>
                      Show all sizes
                    </button>
                  </p>
                )}
                {found.for_other_programs > 0 && (
                  <p className="hint">
                    {plural(found.for_other_programs, "model", "models")} left out: for pictures, sound or video, or
                    without a word about what they are for.
                  </p>
                )}
              </div>
            )}
          </div>
          {shown ? (
            <SearchDetails
              key={shown.repo}
              client={client}
              model={shown}
              downloads={downloads}
              onBack={() => search.choose(null)}
            />
          ) : (
            <div className="search-details" />
          )}
        </div>
      </div>
    </>
  );
}
