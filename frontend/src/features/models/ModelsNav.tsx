import { AudioLines, Boxes, Cpu, FolderCog, Library, MessageSquareText, Scale, Search, Waypoints, Zap } from "lucide-react";
import type { SearchSort } from "../../api/client";
import type { ModelsPage } from "./ModelsScreen";
import { formatBytes } from "./parts";
import type { ModelSearch } from "./useModelSearch";

const PAGES: [ModelsPage, string, typeof Library][][] = [
  [["search", "Find models", Search]],
  [
    ["all", "All models", Library],
    ["chat", "Language models", MessageSquareText],
    ["embedding", "Text embedding", Waypoints],
    ["decision", "Decision models", Scale],
    ["drafter", "Helpers", Zap],
  ],
  [
    ["voice", "Voice", AudioLines],
    ["engine", "Engine", Cpu],
    ["folders", "Model folders", FolderCog],
  ],
];

const SORTS: [SearchSort, string][] = [
  ["best", "Best match"],
  ["likes", "Most likes"],
  ["downloads", "Most downloads"],
  ["updated", "Recently updated"],
];

/** What the search shows, and in which order. */
function SearchFilters({ search }: { search: ModelSearch }) {
  const { query, found, change } = search;
  const limit = found?.limit_bytes ?? 0;
  return (
    <div className="nav-group search-filters">
      <label className="nav-item">
        <input type="checkbox" className="ui-checkbox" checked={query.fits} onChange={(e) => change({ fits: e.target.checked })} />
        <span>
          Fits on this computer
          {limit > 0 && <small>Up to about {formatBytes(limit)} right now</small>}
        </span>
      </label>
      <fieldset>
        <legend className="list-label">Sort by</legend>
        {SORTS.map(([value, label]) => (
          <label key={value} className="nav-item">
            <input
              type="radio"
              className="ui-radio"
              name="model-search-sort"
              checked={query.sort === value}
              onChange={() => change({ sort: value })}
            />
            {label}
          </label>
        ))}
      </fieldset>
    </div>
  );
}

/** The pages of the Models screen, in the sidebar. */
export function ModelsNav({
  page,
  search,
  engineUpdate = false,
  onOpen,
}: {
  page: ModelsPage;
  search: ModelSearch;
  /** A newer version of an installed engine is out */
  engineUpdate?: boolean;
  onOpen: (page: ModelsPage) => void;
}) {
  return (
    <nav className="session-list" aria-label="Models">
      {PAGES.map((group, idx) => (
        <div key={idx} className="nav-group">
          {group.map(([id, label, Icon]) => (
            <button
              key={id}
              type="button"
              className="nav-item"
              aria-current={page === id ? "page" : undefined}
              onClick={() => onOpen(id)}
            >
              <Icon size={15} />
              {label}
              {id === "engine" && engineUpdate && (
                <span className="update-dot" role="img" aria-label="Update available" title="Update available" />
              )}
            </button>
          ))}
        </div>
      ))}
      {page === "search" && <SearchFilters search={search} />}
    </nav>
  );
}

export { Boxes as ModelsIcon };
