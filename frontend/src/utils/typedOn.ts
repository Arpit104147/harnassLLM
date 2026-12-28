/** Saving takes a moment, and nobody waits for it. What is typed or switched meanwhile must not get lost. */

/** Empties a field when its text was saved, unless somebody has gone on typing. */
export const emptied = (sent: string) => (now: string) => (now === sent ? "" : now);

/** What is saved now, together with everything that was changed after it was sent. */
export function withNewer<T extends object>(saved: T, sent: T, now: T): T {
  const next = { ...saved };
  for (const key of Object.keys(now) as (keyof T)[]) if (now[key] !== sent[key]) next[key] = now[key];
  return next;
}
