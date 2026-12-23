import { type ReactNode, useEffect, useRef, useState } from "react";
import { ArrowDownToLine, ArrowLeft, Brain, ExternalLink, Eye, Hammer, Heart, Rocket } from "lucide-react";
import type { DownloadOption, FoundModel, HarnassClient, ModelCard, ModelDetails } from "../../api/client";
import { CopyButton, Markdown } from "../conversation/Markdown";
import { downloadedShare } from "./DownloadsButton";
import { formatAge, formatBytes } from "./parts";
import type { Downloads } from "./useModelSearch";
import { compressionWords } from "../../utils/models";

const FEW = 5;
const FITS: Record<DownloadOption["fits"], string> = {
  now: "",
  alone: "Close other programs first",
  no: "Larger than the memory",
  "": "",
};

/** The recommended version and its neighbours, so the choice stays easy. */
function closest(options: DownloadOption[]): DownloadOption[] {
  const at = Math.max(0, options.findIndex((o) => o.recommended));
  const start = Math.max(0, Math.min(at - 2, options.length - FEW));
  return options.slice(start, start + FEW);
}

function OptionRow({
  repo,
  option,
  downloads,
  closed,
  onProblem,
}: {
  repo: string;
  option: DownloadOption;
  downloads: Downloads;
  /** Cannot be downloaded without an account */
  closed: boolean;
  onProblem: (text: string) => void;
}) {
  const [starting, setStarting] = useState(false);
  const active = downloads.items.find((d) => d.repo === repo && d.option === option.id);
  const words = option.kind === "model" ? compressionWords(option.label) : "";
  const size = formatBytes(option.size_bytes);
  let state: ReactNode = (
    <button
      type="button"
      className={`btn small ${option.recommended ? "primary" : ""}`}
      disabled={starting}
      aria-label={`Download ${option.label}, ${size}`}
      onClick={() => {
        setStarting(true);
        onProblem("");
        void downloads
          .start(repo, option.id)
          .catch((err) => onProblem(err instanceof Error ? err.message : String(err)))
          .finally(() => setStarting(false));
      }}
    >
      <ArrowDownToLine size={13} />
      Download
    </button>
  );
  if (option.here || active?.state === "done") state = <span className="tag ok">On this computer</span>;
  else if (active) {
    const words = { running: "", paused: "Paused ", failed: "Stopped ", done: "" }[active.state];
    state = <span className="option-progress">{`${words}${downloadedShare(active)}%`}</span>;
  } else if (closed) state = null;
  return (
    <li className="option">
      <span className="option-name">
        <span className="mono">{option.label}</span>
        {words && <small className="muted">{words}</small>}
      </span>
      <span className="option-marks">
        {option.vision && (
          <span role="img" aria-label="With its file for pictures" title={`With its file for pictures, ${formatBytes(option.vision.size)}`}>
            <Eye size={14} />
          </span>
        )}
        {option.on_gpu && (
          <span
            className="ok-text"
            role="img"
            aria-label="Fits into the graphics memory"
            title="The file fits into the graphics memory"
          >
            <Rocket size={14} />
          </span>
        )}
        {option.recommended && <span className="tag ok">Recommended</span>}
        {FITS[option.fits] && <span className={option.fits === "no" ? "warn-text" : "muted"}>{FITS[option.fits]}</span>}
      </span>
      <span className="option-size">{size}</span>
      <span className="option-action">{state}</span>
    </li>
  );
}

/** One model: what it is, the versions to download, and the page its maker wrote. */
export function SearchDetails({
  client,
  model,
  downloads,
  onBack,
}: {
  client: HarnassClient;
  /** What the search already said, shown until the rest arrives */
  model: FoundModel;
  downloads: Downloads;
  /** In a small window the list is behind this page */
  onBack: () => void;
}) {
  const [details, setDetails] = useState<ModelDetails | null>(null);
  const [card, setCard] = useState<ModelCard | null>(null);
  const [problem, setProblem] = useState("");
  const [cardProblem, setCardProblem] = useState("");
  const [downloadProblem, setDownloadProblem] = useState("");
  const [all, setAll] = useState(false);
  const [round, setRound] = useState(0);
  const backRef = useRef<HTMLButtonElement | null>(null);
  const { repo, needs_account: closed } = model;
  const { finished } = downloads;

  useEffect(() => {
    let gone = false;
    const say = (show: (text: string) => void) => (err: unknown) =>
      !gone && show(err instanceof Error ? err.message : String(err));
    setProblem("");
    void client.hubModel(repo).then((found) => !gone && setDetails(found), say(setProblem));
    return () => {
      gone = true;
    };
  }, [client, repo, round, finished]);
  useEffect(() => {
    if (closed) return; // its description is not public either
    let gone = false;
    void client.hubCard(repo).then(
      (found) => !gone && setCard(found),
      (err) => !gone && setCardProblem(err instanceof Error ? err.message : String(err)),
    );
    return () => {
      gone = true;
    };
  }, [client, repo, closed]);
  // In a small window this page replaces the list, so the keyboard has to come along
  useEffect(() => {
    if (backRef.current?.offsetParent) backRef.current.focus();
  }, []);

  const known = details ?? model;
  const models = details?.options.filter((o) => o.kind === "model") ?? [];
  const helpers = details?.options.filter((o) => o.kind === "helper") ?? [];
  const facts: [string, string | number | undefined][] = [
    ["Parameters", known.parameters],
    ["Architecture", known.architecture],
    ["Context", details?.context_length ? `${details.context_length.toLocaleString("en")} tokens` : ""],
    ["License", details?.license],
    ["Made from", details?.made_from],
  ];
  const abilities: [boolean | null, typeof Eye, string][] = [
    [known.vision, Eye, "Pictures"],
    [known.tools, Hammer, "Tools"],
    [known.thinking, Brain, "Thinking"],
  ];
  const row = (option: DownloadOption) => (
    <OptionRow
      key={option.id}
      repo={repo}
      option={option}
      downloads={downloads}
      closed={closed}
      onProblem={setDownloadProblem}
    />
  );
  const page = `https://huggingface.co/${repo}`;
  return (
    <article className="search-details" aria-label={repo}>
      <button ref={backRef} type="button" className="text-link back-to-list" onClick={onBack}>
        <ArrowLeft size={14} />
        Back to the list
      </button>
      <header>
        <h2>{repo}</h2>
        <CopyButton text={repo} label="Copy the full name" />
        <span className="grow" />
        <a
          className="btn small"
          href={details?.page ?? page}
          target="_blank"
          rel="noreferrer"
          onClick={(e) => {
            if (!window.__TAURI_INTERNALS__) return;
            e.preventDefault();
            void client.openHubPage(repo).catch((err) => setProblem(String(err?.message ?? err)));
          }}
        >
          <ExternalLink size={13} />
          Web page
        </a>
      </header>
      <p className="search-numbers">
        <span>
          <ArrowDownToLine size={13} aria-hidden="true" /> {known.downloads.toLocaleString("en")} downloads
        </span>
        <span>
          <Heart size={13} aria-hidden="true" /> {known.likes.toLocaleString("en")} likes
        </span>
        {known.updated_at && <span>Updated {formatAge(known.updated_at)}</span>}
      </p>
      {card?.summary && <p className="search-summary">{card.summary}</p>}
      <dl className="search-facts">
        {facts.map(([name, value]) =>
          value ? (
            <div key={name}>
              <dt>{name}</dt>
              <dd>{value}</dd>
            </div>
          ) : null,
        )}
        {abilities.some(([has]) => has) && (
          <div>
            <dt>Can do</dt>
            <dd>
              {abilities.map(([has, Icon, name]) =>
                has ? (
                  <span key={name} className="tag">
                    <Icon size={12} aria-hidden="true" /> {name}
                  </span>
                ) : null,
              )}
            </dd>
          </div>
        )}
      </dl>

      <section aria-label="Versions to download">
        <h3>Download</h3>
        {problem ? (
          <div className="results-note" role="alert">
            <p className="error-text">{problem}</p>
            <button type="button" className="btn small" onClick={() => setRound((n) => n + 1)}>
              Try again
            </button>
          </div>
        ) : !details ? (
          <p className="hint">Looking at the files…</p>
        ) : closed ? (
          <p className="warn-text">
            The maker of this model only gives it to people who sign in on Hugging Face and accept their terms. The app
            has no account there. Open the web page, download the file there, and put it into one of your model folders.
          </p>
        ) : models.length === 0 && helpers.length === 0 ? (
          <p className="hint">There is no complete GGUF file here that this app could run.</p>
        ) : (
          <p className="hint">
            Smaller versions are faster and need less memory, larger ones make fewer mistakes. About{" "}
            {formatBytes(downloads.freeBytes)} are free on your disk.
            {models.length > 0 && !models.some((o) => o.recommended) && " None of these suits this computer well."}
          </p>
        )}
        {downloadProblem && (
          <p className="error-text" role="alert">
            {downloadProblem}
          </p>
        )}
        {models.length > 0 && <ul className="options">{(all ? models : closest(models)).map(row)}</ul>}
        {models.length > FEW && (
          <button type="button" className="text-link" aria-expanded={all} onClick={() => setAll(!all)}>
            {all ? "Show fewer versions" : `Show all ${models.length} versions`}
          </button>
        )}
        {helpers.length > 0 && (
          <details className="helpers">
            <summary>
              {helpers.length === 1 ? "1 helper file" : `${helpers.length} helper files`}
              <span className="muted"> that can make answers faster</span>
            </summary>
            <p className="hint">
              A helper guesses the next words, and the model only checks them. Download one next to the model, then choose
              it in the model&apos;s load settings.
            </p>
            <ul className="options">{helpers.map(row)}</ul>
          </details>
        )}
      </section>

      <section className="search-card" aria-label="Description">
        {card?.text ? (
          <>
            <p className="hint">
              Written by {model.publisher}, not by this app.{card.had_pictures && " Pictures are left out."}
            </p>
            <Markdown text={card.text} />
          </>
        ) : (
          <p className="hint">
            {closed
              ? "Its description is on the web page."
              : card
                ? "There is no description."
                : cardProblem || "Getting the description…"}
          </p>
        )}
      </section>
    </article>
  );
}
