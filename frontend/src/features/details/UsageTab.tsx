import { type FormEvent, type ReactNode, useEffect, useRef, useState } from "react";
import { RefreshCw } from "lucide-react";
import type { CloudSpending, PaidPrice, SessionAnalytics } from "../../api/client";
import { Field } from "../../components/Field";
import type { Harness } from "../../state/useHarness";
import { costWords } from "../../utils/cloudKeys";
import { formatDuration, formatWorked } from "../../utils/describe";
import { saveTextFile } from "../../utils/exportChat";

type Figure = SessionAnalytics["input_tokens"];
type Source = Figure["source"];

/** Where a number comes from, as the analytics say it */
const SOURCE_WORDS: Record<Source, string> = {
  provider: "reported",
  counted: "counted",
  measured: "measured",
  estimated: "estimated",
  mixed: "partly estimated",
  unknown: "",
  not_applicable: "",
};
const KIND_WORDS: Record<string, string> = {
  archive: "Archive",
  fast_compress: "Fast compress",
  smart_compress: "Smart compress",
};
const CHECK_WORDS = [
  ["passed", "Passed"],
  ["failed", "Failed"],
  ["skipped", "Skipped"],
  ["unavailable", "Did not start or end"],
  ["unverified", "No result"],
] as const;
const CURRENCIES = ["USD", "EUR", "INR", "CNY"];
const PRICE_KEY = "harnass_paid_price";
const EVENTS_AT_ONCE = 5;

const count = (value: number) => value.toLocaleString();
const tokens = (value: number) => `${count(value)} tokens`;
const percent = (value: number) => `${Math.round(value * 100)}%`;
const megabytes = (value: number) => `${count(Math.round(value))} MB`;

/** One number with its source. `note` shows below it once somebody asks where the numbers come from. */
function Row({ label, source, note, children }: { label: string; source?: Source; note?: string; children: ReactNode }) {
  return (
    <div className="fact usage">
      <dt>{label}</dt>
      <dd>
        {children} {source && SOURCE_WORDS[source] && <small className="muted">{SOURCE_WORDS[source]}</small>}
      </dd>
      {note && <dd className="hint">{note}</dd>}
    </div>
  );
}

function Part({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title}>
      <h3 className="list-label">{title}</h3>
      {children}
    </section>
  );
}

/** A sum of money, also when it is nothing. No sum at all means that nobody knows it. */
function moneyWords(amounts: Record<string, number>): string {
  const [currency] = Object.keys(amounts);
  return currency ? costWords({ costs: amounts } as CloudSpending, currency) : "Unknown";
}

function savedPrice(): PaidPrice | null {
  try {
    const kept = JSON.parse(window.localStorage.getItem(PRICE_KEY) ?? "null") as PaidPrice | null;
    return kept && kept.read >= 0 && kept.write >= 0 && CURRENCIES.includes(kept.currency) ? kept : null;
  } catch {
    return null;
  }
}

/** Asks for the price of another model, to see what the same tokens would cost there */
function PriceForm({ price, onSet }: { price: PaidPrice | null; onSet: (price: PaidPrice | null) => void }) {
  const send = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const typed = new FormData(e.currentTarget);
    const cached = String(typed.get("cached"));
    onSet({
      read: Number(typed.get("read")),
      write: Number(typed.get("write")),
      cached: cached ? Number(cached) : null,
      currency: String(typed.get("currency")),
    });
  };
  const amount = { type: "number", min: 0, step: "any", className: "input-line" } as const;
  return (
    <form className="usage-price" aria-label="Price of a paid model" onSubmit={send}>
      <p className="hint">What another model asks for a million tokens. The app only calculates with it, nobody is charged.</p>
      <Field label="Reading">
        <input {...amount} name="read" required defaultValue={price?.read} />
      </Field>
      <Field label="Writing">
        <input {...amount} name="write" required defaultValue={price?.write} />
      </Field>
      <Field label="Reading from the cache" hint="Leave it empty when it costs the same.">
        <input {...amount} name="cached" defaultValue={price?.cached ?? undefined} />
      </Field>
      <Field label="Currency">
        <select name="currency" className="input-line ui-select" defaultValue={price?.currency ?? "USD"}>
          {CURRENCIES.map((name) => (
            <option key={name}>{name}</option>
          ))}
        </select>
      </Field>
      <div className="field-row">
        <button type="submit" className="btn">
          Calculate
        </button>
        {price && (
          <button type="button" className="btn plain" onClick={() => onSet(null)}>
            Remove the price
          </button>
        )}
      </div>
    </form>
  );
}

function Costs({ use, why, price, onPrice }: {
  use: SessionAnalytics;
  why: boolean;
  price: PaidPrice | null;
  onPrice: (price: PaidPrice | null) => void;
}) {
  const [asking, setAsking] = useState(false);
  const { cost, paid_equivalent: equivalent } = use;
  const here = cost.source === "not_applicable";
  return (
    <Part title="Cost">
      <dl className="facts">
        {/* The app works it out itself, so it is never called reported */}
        <Row label="Paid" source={cost.source === "provider" ? "counted" : cost.source} note={here ? "" : cost.note}>
          {here ? "Nothing, the model runs on this computer" : moneyWords(cost.amounts)}
        </Row>
        {cost.service_requests > 0 && (
          <Row label="Requests that cost nothing" source="counted">
            {count(cost.free_requests)} of {count(cost.service_requests)}
          </Row>
        )}
        <Row label="Would have cost" source={price ? equivalent.source : undefined} note={price && why ? equivalent.note : ""}>
          {price ? moneyWords(equivalent.amounts) : "No price to compare with"}{" "}
          <button type="button" className="text-link" aria-expanded={asking} onClick={() => setAsking(!asking)}>
            {price ? "Change the price" : "Set a price"}
          </button>
        </Row>
      </dl>
      {asking && (
        <PriceForm
          price={price}
          onSet={(next) => {
            onPrice(next);
            setAsking(false);
          }}
        />
      )}
    </Part>
  );
}

function Shortenings({ use, why }: { use: SessionAnalytics; why: boolean }) {
  const [all, setAll] = useState(false);
  const found = use.compressions;
  const events = [...found.events].reverse();
  if (events.length === 0 && !found.summary_requests.value) {
    return (
      <Part title="Shortenings">
        <p className="hint">This chat was never shortened.</p>
      </Part>
    );
  }
  const who = (automatic: boolean | null) => (automatic === null ? "" : automatic ? "by itself" : "by you");
  const when = (at: string) =>
    at && new Date(at).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  return (
    <Part title="Shortenings">
      <ul className="plain-list" aria-label={`Shortenings, the last one first: ${events.length}`}>
        {(all ? events : events.slice(0, EVENTS_AT_ONCE)).map((event, index) => (
          <li key={index} className="fact usage">
            <span>
              {KIND_WORDS[event.kind] ?? "Unknown kind"}{" "}
              <small className="muted">{[who(event.automatic), when(event.at)].filter(Boolean).join(", ")}</small>
            </span>
            {event.tokens_before === null || event.tokens_after === null ? (
              <span>Size unknown</span>
            ) : (
              <span>
                {count(event.tokens_before)} to {tokens(event.tokens_after)}{" "}
                <small className="muted">{SOURCE_WORDS.estimated}</small>
              </span>
            )}
          </li>
        ))}
      </ul>
      {!all && events.length > EVENTS_AT_ONCE && (
        <button type="button" className="btn plain" onClick={() => setAll(true)}>
          Show all {events.length} shortenings
        </button>
      )}
      {!!found.summary_requests.value && (
        <dl className="facts">
          <Row label="Summaries by the model" source="counted" note={why ? found.summary_requests.note : ""}>
            {count(found.summary_requests.value)}
          </Row>
          <Amount label="Read for them" figure={found.summary_input_tokens} show={tokens} />
          <Amount label="Written for them" figure={found.summary_output_tokens} show={tokens} />
          <Amount label="Time for them" figure={found.summary_time_ms} show={formatDuration} />
        </dl>
      )}
    </Part>
  );
}

/** A figure of the analytics. What nobody knows is said, and never shown as 0. */
function Amount({ label, figure, show = count, note }: { label: string; figure: Figure; show?: (value: number) => string; note?: string }) {
  return (
    <Row label={label} source={figure.source} note={note}>
      {figure.value === null ? "Unknown" : show(figure.value)}
    </Row>
  );
}

function Checks({ use, why }: { use: SessionAnalytics; why: boolean }) {
  const { verification: checks, correction_rounds: rounds } = use;
  return (
    <Part title="Checks and repairs">
      <dl className="facts">
        {checks.source === "unknown" ? (
          <Row label="Test runs" note={why ? checks.note : ""}>
            None recorded
          </Row>
        ) : (
          CHECK_WORDS.filter(([key]) => checks[key] > 0 || key === "passed" || key === "failed").map(([key, words]) => (
            <Row key={key} label={words} source={checks.source}>
              {count(checks[key])}
            </Row>
          ))
        )}
        <Amount label="Repairs by the model" figure={rounds} note={why ? rounds.note : ""} />
        {(rounds.value ?? 0) > 1 && <Amount label="Most in one task" figure={use.most_correction_rounds} />}
      </dl>
    </Part>
  );
}

function Agents({ use }: { use: SessionAnalytics }) {
  return (
    <Part title="Agents">
      <p className="hint">A part of the numbers above, not added to them again.</p>
      {use.agents.map((agent) => (
        <dl key={agent.role} className="facts" aria-label={agent.role}>
          <Row label={agent.role.charAt(0).toUpperCase() + agent.role.slice(1)} source="counted">
            {agent.requests === 1 ? "1 request" : `${count(agent.requests)} requests`}
          </Row>
          <Row label="Read" source={agent.source}>
            {tokens(agent.input_tokens)}
            {agent.cached_input_tokens > 0 && `, ${count(agent.cached_input_tokens)} from the cache`}
          </Row>
          <Row label="Written" source={agent.source}>
            {tokens(agent.output_tokens)}
          </Row>
          <Row label="Paid" source={Object.keys(agent.cost).length ? (agent.source === "provider" ? "counted" : agent.source) : "unknown"}>
            {moneyWords(agent.cost)}
          </Row>
        </dl>
      ))}
    </Part>
  );
}

function Numbers({ use, why, price, onPrice }: {
  use: SessionAnalytics;
  why: boolean;
  price: PaidPrice | null;
  onPrice: (price: PaidPrice | null) => void;
}) {
  const about = (figure: Figure) => (why ? figure.note : "");
  return (
    <>
      <Part title="Tokens">
        <dl className="facts">
          <Amount label="Read" figure={use.input_tokens} show={tokens} note={about(use.input_tokens)} />
          <Amount label="Of it, new" figure={use.new_input_tokens} show={tokens} note={about(use.new_input_tokens)} />
          <Amount label="Of it, from the cache" figure={use.cached_input_tokens} show={tokens} note={about(use.cached_input_tokens)} />
          <Amount label="Cache hit rate" figure={use.cache_hit_rate} show={percent} note={about(use.cache_hit_rate)} />
          <Amount label="Written" figure={use.output_tokens} show={tokens} note={about(use.output_tokens)} />
          <Amount label="Of it, thinking" figure={use.reasoning_tokens} show={tokens} />
        </dl>
      </Part>
      <Part title="Work and time">
        <dl className="facts">
          <Amount label="Requests to the model" figure={use.api_requests} note={about(use.api_requests)} />
          <Amount label="Tool calls" figure={use.tool_calls} />
          <Amount label="Of them, failed or not allowed" figure={use.failed_tool_calls} />
          <Amount
            label="Time of the model"
            figure={use.model_time_ms}
            show={formatDuration}
            note={about(use.model_time_ms)}
          />
          <Amount
            label="First to last message"
            figure={use.wall_time_ms}
            show={(ms) => formatWorked(ms / 1000)}
            note={about(use.wall_time_ms)}
          />
        </dl>
      </Part>
      <Costs use={use} why={why} price={price} onPrice={onPrice} />
      <Part title="Memory (RAM)">
        <dl className="facts">
          <Amount label="At most" figure={use.ram_peak_mb} show={megabytes} note={about(use.ram_peak_mb)} />
          <Amount label="On average" figure={use.ram_average_mb} show={megabytes} />
        </dl>
        <p className="hint">Of the app alone. The model server, which needs the most, is not in it.</p>
      </Part>
      <Shortenings use={use} why={why} />
      <Checks use={use} why={why} />
      {use.agents.length > 0 && <Agents use={use} />}
    </>
  );
}

/** Saves what the chat used and cost, for comparing models and runs */
function UsageExport({ h, price }: { h: Harness; price: PaidPrice | null }) {
  const [said, setSaid] = useState("");
  const session = h.activeSession;
  const save = (format: "json" | "csv") => async () => {
    if (!session || !h.client) return;
    setSaid("");
    try {
      const text = await h.client.usageExport(session.id, format, price);
      saveTextFile(`usage-${session.id}.${format}`, text, format === "csv" ? "text/csv;charset=utf-8" : "application/json");
    } catch {
      setSaid("The usage could not be saved. Try again.");
    }
  };
  return (
    <div>
      <div className="field-row">
        <button type="button" className="btn" disabled={!session} aria-describedby="about-usage" onClick={save("json")}>
          Save as JSON
        </button>
        <button type="button" className="btn" disabled={!session} aria-describedby="about-usage" onClick={save("csv")}>
          Save as CSV
        </button>
      </div>
      <p className="hint" id="about-usage">
        Everything on this page, with the changed files and the source of each number.
      </p>
      <span role="status">{said}</span>
    </div>
  );
}

/**
 * What the open chat used and cost. It is read when this part opens and again after each answer, never in between:
 * a long chat has to be read as a whole for it.
 */
export function UsageTab({ h }: { h: Harness }) {
  const { client } = h;
  const sessionId = h.activeSession?.id;
  const answering = h.live !== null;
  const [use, setUse] = useState<SessionAnalytics | null>(null);
  const [error, setError] = useState("");
  const [why, setWhy] = useState(false);
  const [price, setPrice] = useState(savedPrice);
  const [asked, setAsked] = useState(0);
  const shown = useRef("");

  useEffect(() => {
    const wanted = JSON.stringify([sessionId, price, asked]);
    // What an answer in progress uses comes once it has ended
    if (!client || !sessionId || (answering && shown.current === wanted)) return;
    let gone = false;
    client.usage(sessionId, price).then(
      (found) => {
        if (gone) return;
        shown.current = wanted;
        setUse(found);
        setError("");
      },
      () => !gone && setError("The usage could not be read. Try again."),
    );
    return () => {
      gone = true;
    };
  }, [client, sessionId, price, asked, answering]);

  const keepPrice = (next: PaidPrice | null) => {
    if (next) window.localStorage.setItem(PRICE_KEY, JSON.stringify(next));
    else window.localStorage.removeItem(PRICE_KEY);
    setPrice(next);
  };
  const empty = use !== null && !use.api_requests.value && !use.cost.service_requests && use.agents.length === 0;

  return (
    <>
      <div className="field-row">
        <button type="button" className="text-link" aria-expanded={why} onClick={() => setWhy(!why)}>
          {why ? "Hide where the numbers come from" : "Where do the numbers come from?"}
        </button>
        <span className="grow" />
        {sessionId && (
          <button type="button" className="ghost-btn" aria-label="Read the usage again" title="Read again" onClick={() => setAsked(asked + 1)}>
            <RefreshCw size={13} />
          </button>
        )}
      </div>
      {why && (
        <p className="hint">
          Reported: the model server or the service said it. Counted and measured: the app did, from what it saved and with a
          clock. Estimated: the app could only guess. Unknown: nobody said it.
        </p>
      )}
      {error && <p className="error-text">{error}</p>}
      {!sessionId || empty ? (
        <p className="hint">What this chat uses and costs shows here after the first answer.</p>
      ) : use ? (
        <Numbers use={use} why={why} price={price} onPrice={keepPrice} />
      ) : (
        !error && <p className="hint">Loading.</p>
      )}
      {why && use?.notes.map((note) => <p key={note} className="hint">{note}</p>)}
      <UsageExport h={h} price={price} />
    </>
  );
}
