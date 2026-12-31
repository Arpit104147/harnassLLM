import type { RolloverMode } from "../../api/client";

/** How the app shortens a chat by itself */
export type AutoStrategy = "archive" | "fast_compress" | "smart_compress";
/** The five choices for a long chat, as one menu shows them */
export type Shortening = AutoStrategy | "ask" | "off";

export const SHORTENING_CHOICES: [Shortening, string][] = [
  ["archive", "Automatically archive older messages"],
  ["fast_compress", "Automatically fast compress"],
  ["smart_compress", "Automatically smart compress"],
  ["ask", "Remind me first"],
  ["off", "Do nothing"],
];

/** The choice that the two settings of the backend stand for. Archive is what an old setting means. */
export function shorteningOf(mode: RolloverMode, strategy?: string | null): Shortening {
  if (mode !== "auto") return mode;
  return strategy === "fast_compress" || strategy === "smart_compress" ? strategy : "archive";
}

/** What counts in an open chat: its own choice, or that of the settings. A style left there from before counts no more. */
export function shorteningOfChat(
  chat?: { rollover_mode?: RolloverMode; auto_rollover_strategy?: string } | null,
  settings?: { rollover_mode: RolloverMode; auto_rollover_strategy?: string } | null,
): Shortening {
  const usual = settings?.rollover_mode === "auto" ? settings.auto_rollover_strategy : "archive";
  return shorteningOf(chat?.rollover_mode ?? settings?.rollover_mode ?? "auto", chat?.auto_rollover_strategy || usual);
}

/** The three ways to shorten a chat now, as the reminder in the chat offers them */
export const SHORTEN_NOW = [
  ["archive", "Archive", "Older messages go to the archive, without a summary."],
  ["fast-compress", "Fast compress", "The app writes a short summary, without calling the model."],
  ["compress", "Smart compress", "The model writes a summary, which takes time on this computer, or tokens and credits online."],
] as const;
export type ShortenNow = (typeof SHORTEN_NOW)[number][0];

/** The two settings of the backend for one choice. Remind me and Do nothing keep the style that was chosen before. */
export function shorteningSettings(choice: Shortening): { rollover_mode: RolloverMode; auto_rollover_strategy?: AutoStrategy } {
  return choice === "ask" || choice === "off"
    ? { rollover_mode: choice }
    : { rollover_mode: "auto", auto_rollover_strategy: choice };
}

/** What a choice means. Smart compress is the only one that asks the model, and that has a price. The settings are for
 * all chats, whatever their model is, so there `online` is left out and both prices are named. */
export function shorteningHint(choice: Shortening, online?: boolean): string {
  switch (choice) {
    case "smart_compress":
      if (online === undefined) {
        return (
          "Each time, the model of the chat writes a summary of the older messages. On this computer, that takes extra time " +
          "and compute. With an online model, it uses extra tokens and API credits."
        );
      }
      return online
        ? "Each time, the online model writes a summary of the older messages. That uses extra tokens and API credits."
        : "Each time, your model writes a summary of the older messages. That takes extra time and compute on this computer.";
    case "fast_compress":
      return "Archives older messages and writes a short summary on your computer, without calling the model.";
    case "archive":
      return "Archives older messages on your computer, without calling the model.";
    case "ask":
      return "Says when the chat gets long, offers three ways to shorten it, and does nothing until you choose.";
    case "off":
      return "Never shortens the chat. When the model can hold no more, the app says so.";
  }
}
