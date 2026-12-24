import { Markdown } from "../conversation/Markdown";
import { linkSources } from "./report";
import type { Research } from "../../api/client";
import "./ideas.css";

/** One row for each idea: how close what exists already is, in words. */
export function IdeaList({ research, known }: { research: Research; known: Set<number> }) {
  const ideas = research.parts.filter((p) => p.kind === "idea" && p.status === "done");
  if (ideas.length === 0) return null;
  return (
    <section aria-label="Ideas">
      <h3>Ideas</h3>
      <ol className="ideas">
        {ideas.map((idea) => (
          <li key={idea.id}>
            <h4>{idea.question}</h4>
            <span className="idea-state">{idea.result}</span>
            <Markdown text={linkSources(idea.text ?? "", known)} />
          </li>
        ))}
      </ol>
    </section>
  );
}
