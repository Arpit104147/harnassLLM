/**
 * From 0.8.7 to 0.9.0, the app could answer a question with an animation. It stands in the answer as JSON.
 * Old chats still show what its steps said.
 */
interface OldData {
  title: string;
  steps: { title: string; say: string }[];
}

function read(code: string): OldData | null {
  try {
    const found = JSON.parse(code) as OldData;
    return Array.isArray(found.steps) && found.steps.length > 0 ? found : null;
  } catch {
    return null;
  }
}

const BLOCK_RE = /```animation\n(\{.*\})\n```/g;
/** What an animation said, to copy it as text. */
export const asText = (text: string) =>
  text.replace(BLOCK_RE, (block, code: string) => {
    const old = read(code);
    return old ? [old.title, "", ...old.steps.map((s, n) => `${n + 1}. ${s.title}: ${s.say}`)].join("\n") : block;
  });

export function OldAnimation({ code }: { code: string }) {
  const old = read(code);
  if (!old) return null;
  return (
    <>
      <p>
        <strong>{old.title}</strong>
      </p>
      <ol>
        {old.steps.map((step, n) => (
          <li key={n}>
            <strong>{step.title}:</strong> {step.say}
          </li>
        ))}
      </ol>
    </>
  );
}
