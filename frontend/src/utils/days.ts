import type { TimelineEntry } from "../state/timeline";

/**
 * The date to write above the first message of each day, by the id of that message. A
 * conversation that is only from today gets none. Days are those of the local time zone.
 */
export function dayLines(timeline: TimelineEntry[], now = new Date()): Map<string, string> {
  const lines = new Map<string, string>();
  let day = "";
  let allToday = true;
  for (const entry of timeline) {
    if (entry.kind === "divider" || !entry.createdAt) continue;
    const at = new Date(entry.createdAt);
    if (at.toDateString() === day) continue;
    day = at.toDateString();
    allToday &&= day === now.toDateString();
    const year = at.getFullYear() === now.getFullYear() ? undefined : "numeric";
    lines.set(entry.id, at.toLocaleDateString("en-GB", { day: "numeric", month: "long", year }));
  }
  return allToday ? new Map() : lines;
}
