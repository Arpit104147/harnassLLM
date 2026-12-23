import type { RuntimeSettingsResponse } from "../api/client";

/** How the app names the user: in full, for the greeting, and as initials. None without a name. */
export function userNames(settings: RuntimeSettingsResponse | null) {
  const name = settings?.profile_name?.trim() ?? "";
  const call = settings?.profile_call?.trim() ?? "";
  const full = name || call;
  if (!full) return null;
  const words = full.split(/\s+/);
  const ends = words.length > 1 ? [words[0], words[words.length - 1]] : words;
  // Whole characters, so that no letter is cut in half
  const initials = ends.map((word) => Array.from(word)[0]).join("").toUpperCase();
  return { full, greeting: call || words[0], initials };
}
