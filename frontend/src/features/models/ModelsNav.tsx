import { Boxes, Cpu, FolderCog, Library, MessageSquareText, Scale, Waypoints, Zap } from "lucide-react";
import type { ModelsPage } from "./ModelsScreen";

const PAGES: [ModelsPage, string, typeof Library][][] = [
  [
    ["all", "All models", Library],
    ["chat", "Language models", MessageSquareText],
    ["embedding", "Text embedding", Waypoints],
    ["decision", "Decision models", Scale],
    ["drafter", "Helpers", Zap],
  ],
  [
    ["engine", "Engine", Cpu],
    ["folders", "Model folders", FolderCog],
  ],
];

/** The pages of the Models screen, in the sidebar. */
export function ModelsNav({ page, onOpen }: { page: ModelsPage; onOpen: (page: ModelsPage) => void }) {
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
            </button>
          ))}
        </div>
      ))}
    </nav>
  );
}

export { Boxes as ModelsIcon };
