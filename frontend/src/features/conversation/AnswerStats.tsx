import type { AnswerTiming } from "../../api/client";
import { formatDuration, formatSpeed } from "../../utils/describe";

/** One small line under an answer: how fast it was read and written, and how long it took. */
export function AnswerStats({ timing: t }: { timing: AnswerTiming }) {
  const about = t.estimated ? "~" : "";
  const writing = formatSpeed(t.written_tokens, t.write_ms);
  const reading = formatSpeed(t.read_tokens, t.read_ms);
  const total = t.first_token_ms != null && t.write_ms != null ? t.first_token_ms + t.write_ms : null;
  const facts: [string, string | null][] = [
    [
      t.guessed_tokens > 0
        ? `How fast the answer was written. ${t.guessed_tokens.toLocaleString()} of ` +
          `${t.written_tokens.toLocaleString()} tokens were guessed ahead`
        : "How fast the answer was written",
      writing && `${writing} tok/s`,
    ],
    ["Length of the answer", `${t.written_tokens.toLocaleString()} tokens`],
    [
      "Time from sending to the first word",
      t.first_token_ms != null ? `${formatDuration(t.first_token_ms)} to first token` : null,
    ],
    [
      t.estimated
        ? "How fast the prompt was read. Worked out by the app, because the engine does not report it"
        : "How fast the prompt was read. Text the engine still remembered is not counted",
      reading && `prompt ${t.read_tokens.toLocaleString()} tokens at ${about}${reading} tok/s`,
    ],
    ["Reading and writing together", total != null ? `${formatDuration(total)} total` : null],
  ];
  return (
    <span className="answer-stats" aria-label="Speed of this answer">
      {facts.map(([title, text]) =>
        text ? (
          <span key={title} title={title}>
            {text}
          </span>
        ) : null,
      )}
    </span>
  );
}
