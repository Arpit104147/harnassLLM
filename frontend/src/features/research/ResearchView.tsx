import { type ReactNode, useCallback, useMemo, useRef, useState } from "react";
import { Check, CircleDashed, CircleDot, CircleSlash, Play, TextQuote } from "lucide-react";
import { LinkContext, Markdown } from "../conversation/Markdown";
import { citesASource, isSettled, isWorking, linkSources, partLabel, progressLine, spokenDay } from "./report";
import { OwnFiles } from "./OwnFiles";
import { SourcePanel } from "./SourcePanel";
import { type Cite, CitationButtons } from "./citations";
import { IdeaList } from "./IdeaList";
import type { ResearchPart as Part, Research } from "../../api/client";

const WEB = { auto: "Web: Automatic", always: "Web: Always", never: "Web: Never" };
const DEPTH = { short: "Short", thorough: "Thorough" };
const AIM = {
  find: "Find out",
  solve: "Solve a problem",
  discover: "Find new ideas",
  compare: "Compare papers",
};

function PartIcon({ status }: { status: Part["status"] }) {
  if (status === "done") return <Check size={15} className="part-done" />;
  if (status === "not_found") return <CircleSlash size={15} />;
  if (status === "open") return <CircleDashed size={15} />;
  return <CircleDot size={15} className="part-active" />;
}

/** The parts, the report as far as it is written, and its sources. */
export function ResearchView({
  research,
  running,
  step,
  onContinue,
  onFinish,
  onCite,
  onNext,
}: {
  research: Research;
  /** This window or another one works on it right now */
  running: boolean;
  /** What the app does right now, if this window hears it */
  step?: string;
  onContinue: () => void;
  onFinish: () => void;
  onCite?: Cite;
  /** Start a new research with one of the next questions */
  onNext?: (question: string) => void;
}) {
  const [shown, setShown] = useState<number | null>(null);
  const anchor = useRef<HTMLElement | null>(null);
  const known = useMemo(() => new Set(research.sources.map((s) => s.n)), [research.sources]);
  const source = research.sources.find((s) => s.n === shown);

  const open = useCallback((n: number, at: HTMLElement) => {
    const again = anchor.current === at;
    anchor.current = again ? null : at;
    setShown(again ? null : n);
  }, []);
  const close = (back: boolean) => {
    if (back) anchor.current?.focus();
    anchor.current = null;
    setShown(null);
  };
  const number = useCallback(
    (href: string, children: ReactNode) => {
      const n = Number(href.match(/^#source-(\d+)$/)?.[1]);
      if (!n) return null;
      return (
        <button
          type="button"
          className="cite"
          aria-label={`Source ${n}`}
          aria-haspopup="dialog"
          onClick={(e) => open(n, e.currentTarget)}
        >
          {children}
        </button>
      );
    },
    [open],
  );

  // The text of a single part is the answer already
  const single = research.parts.length === 1 && research.parts[0].kind !== "way" && Boolean(research.answer);
  const written = single ? [] : research.parts.filter((p) => p.status === "done" && p.text && p.kind !== "idea");
  const missing = research.parts.filter((p) => p.status === "not_found");
  const ways = research.parts.filter((p) => p.kind === "way");
  const solving = research.aim === "solve";
  const answerName = solving ? "Result" : "Short answer";
  const stopped = !running && research.status !== "done";
  const canFinish = stopped && !research.answer && research.parts.some((p) => p.status === "done");

  return (
    <LinkContext value={number}>
      <article className="research" aria-label="Research">
        <header>
          <h2 className="research-question">{research.question}</h2>
          <p className="research-choices">
            {AIM[research.aim]} · {WEB[research.web]} · {DEPTH[research.depth]}
          </p>
        </header>
        {research.note && <p className="research-note">{research.note}</p>}

        {research.parts.length > 0 && (
          <ol className="research-parts" aria-label="Parts of the question">
            {research.parts.map((part) => (
              <li key={part.id} className={isSettled(part) || part.status === "open" ? "" : "active"}>
                <PartIcon status={part.status} />
                <span className="part-question">{part.question}</span>
                <span className="part-label">{partLabel(part)}</span>
              </li>
            ))}
          </ol>
        )}

        <p className="sr-only" role="status">
          {stopped ? "The research is paused." : progressLine(research)}
        </p>
        {running && isWorking(research) && (
          <p className="research-progress" aria-hidden="true">
            <span className="spinner" />
            <span>{step || progressLine(research)}</span>
            {step && research.parts.length > 0 && <span className="muted">{progressLine(research)}</span>}
          </p>
        )}
        {stopped && (
          <div className="research-stopped">
            <span>{research.status === "failed" ? "The research stopped with a problem." : "Paused."}</span>
            <button type="button" className="btn primary" onClick={onContinue}>
              <Play size={14} />
              Continue
            </button>
            {canFinish && (
              <button type="button" className="btn" onClick={onFinish}>
                <TextQuote size={14} />
                Finish with what is there
              </button>
            )}
          </div>
        )}

        {research.answer && (
          <section className="research-answer" aria-label={answerName}>
            <h3>{answerName}</h3>
            {/* The heading says "Result" already, the saved report needs the word */}
            <Markdown text={linkSources(research.answer.replace(/^\*\*Result: /, "**"), known)} />
          </section>
        )}
        {!research.answer && running && written.length > 0 && (
          <p className="research-later">The {answerName.toLowerCase()} comes when all parts are done.</p>
        )}
        {written.map((part) => (
          <section key={part.id} aria-label={part.question}>
            <h3>
              {part.kind === "way" && `Way ${ways.indexOf(part) + 1}: `}
              {part.question}
            </h3>
            {part.kind === "way" ? (
              <p className="unchecked">The steps are the model's. The app did the arithmetic.</p>
            ) : (
              !citesASource(part.text) && <p className="unchecked">From the model, not checked</p>
            )}
            <Markdown text={linkSources(part.text, known)} />
          </section>
        ))}
        <IdeaList research={research} known={known} />
        {missing.length > 0 && (
          <section aria-label="Not found">
            <h3>Not found</h3>
            <ul>
              {missing.map((part) => (
                <li key={part.id}>{part.question}</li>
              ))}
            </ul>
          </section>
        )}
        {research.status === "done" && (research.gaps?.length ?? 0) > 0 && (
          <section aria-label="Still open">
            <h3>Still open</h3>
            <Markdown text={linkSources(research.gaps!.map((g) => `- ${g.text} [${g.source}]`).join("\n"), known)} />
          </section>
        )}
        {onNext && !running && research.status === "done" && (research.next?.length ?? 0) > 0 && (
          <section className="research-next" aria-label="Ask next">
            <h3>Ask next</h3>
            {research.next!.map((question) => (
              <button key={question} type="button" className="btn" onClick={() => onNext(question)}>
                {question}
              </button>
            ))}
          </section>
        )}
        {research.sources.length > 0 && (
          <section className="research-sources" aria-label="Sources">
            <h3>Sources</h3>
            <ol>
              {research.sources.map((s) => (
                <li key={s.n}>
                  <button
                    type="button"
                    className="cite"
                    aria-label={`Source ${s.n}`}
                    aria-haspopup="dialog"
                    onClick={(e) => open(s.n, e.currentTarget)}
                  >
                    {s.n}
                  </button>
                  {s.kind === "file" ? (
                    <span>{s.title}</span>
                  ) : (
                    <a href={s.url} target="_blank" rel="noreferrer">
                      {s.title}
                    </a>
                  )}
                  <span className="source-site">
                    {s.site}
                    {s.date && <span title="Last change of the page"> · {spokenDay(s.date)}</span>}
                  </span>
                </li>
              ))}
            </ol>
            {onCite && <CitationButtons cite={onCite} />}
          </section>
        )}
        <OwnFiles research={research} />
        {source && <SourcePanel key={source.n} source={source} research={research} anchor={anchor} onClose={close} />}
      </article>
    </LinkContext>
  );
}
