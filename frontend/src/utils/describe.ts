import type { ToolItem } from "../state/timeline";

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

/** Sessions saved by earlier versions call the tools by these names. */
const EARLIER_NAMES: Record<string, string> = {
  fs_read: "read",
  fs_edit: "edit",
  fs_search: "search",
  exec_cmd: "run",
  graph_query: "map",
  write: "edit",
  write_file: "edit",
  create_file: "edit",
};

export function toolName(item: ToolItem): string {
  return EARLIER_NAMES[item.call.name] ?? item.call.name;
}

/** What an edit changed, how many hunks/lines it touched, and the step that takes it back. */
export function editOf(item: ToolItem): {
  diff: string;
  step?: number;
  editCount?: number;
  added: number;
  removed: number;
} {
  const edited = toolName(item) === "edit" && item.result?.ok ? item.result.output : "";
  const step = edited.match(/snapshot=step_(\d+)/);
  const count = edited.match(/\((\d+)\s+edits,/);
  const counts = edited.match(/\+(\d+)\s+-(\d+)/);
  // Earlier versions put the change into the text for the model
  const inText = edited.includes("\n@@ ") ? edited.split("\nFresh anchors:")[0].trimEnd() : "";
  const diff = item.result?.diff || inText;
  let added = counts ? Number(counts[1]) : 0;
  let removed = counts ? Number(counts[2]) : 0;
  if (!counts && diff) {
    const parsed = readDiff(diff);
    added = parsed.added;
    removed = parsed.removed;
  }
  return {
    diff,
    step: step ? Number(step[1]) : undefined,
    editCount: count ? Number(count[1]) : undefined,
    added,
    removed,
  };
}

/** The file, command or search a tool call is about. */
export function toolTarget(item: ToolItem): string {
  const args = item.call.arguments ?? {};
  if (!(toolName(item) in ROW_VERBS)) {
    // An extra tool. Nobody knows which of its arguments matters most
    const all = Object.entries(args).map(([key, value]) => `${key}: ${text(value) || JSON.stringify(value)}`);
    return all.join(", ").slice(0, 200);
  }
  if (toolName(item) === "search") return [text(args.pattern), text(args.path)].filter(Boolean).join(" in ");
  if (toolName(item) === "explore") return text(args.question);
  if (toolName(item) === "analyze") return text(args.title);
  return [args.path, args.command, args.query, args.target, args.url, args.server_id].map(text).find(Boolean) ?? "";
}

const ROW_VERBS: Record<string, string> = {
  read: "Read",
  edit: "Edit",
  search: "Search",
  run: "Run",
  map: "Look at the project map",
  explore: "Explore",
  recall: "Look up earlier messages",
  web: "Web",
  analyze: "Work with the data in Python",
  server_start: "Start the server",
  server_logs: "Read the log of the server",
  server_stop: "Stop the server",
  inspect_page: "Look at the page",
};

/** One line for a single step, such as "Read src/app.py". */
export function describeTool(item: ToolItem): string {
  const verb = ROW_VERBS[toolName(item)] ?? item.call.name;
  const target = toolTarget(item);
  return toolName(item) === "analyze" && target ? `${verb}: ${target}` : `${verb} ${target}`.trim();
}

/** For a long text of which only the start is shown. One line can be long as well. */
export const showAll = (lines: number) => (lines > 1 ? `Show all ${lines} lines` : "Show all");

const times = (n: number) => (n === 1 ? "once" : n === 2 ? "twice" : `${n} times`);
const things = (n: number, one: string) => (n === 1 ? `1 ${one}` : `${n} ${one}s`);

/** One line for several steps, such as "Read 3 files, searched twice, ran 1 command". */
export function describeTools(items: ToolItem[]): string {
  const byName = new Map<string, ToolItem[]>();
  for (const item of items) {
    const name = toolName(item);
    byName.set(name, [...(byName.get(name) ?? []), item]);
  }
  const files = (list: ToolItem[]) => new Set(list.map(toolTarget)).size;
  const parts = [...byName].map(([name, list]) => {
    switch (name) {
      case "read":
        return `read ${things(files(list), "file")}`;
      case "edit": {
        const totalEdits = list.reduce((sum, item) => sum + (editOf(item).editCount ?? 1), 0);
        const fileCount = files(list);
        const suffix = totalEdits > list.length ? ` (${totalEdits} edits)` : "";
        return `edited ${things(fileCount, "file")}${suffix}`;
      }
      case "search":
        return `searched ${times(list.length)}`;
      case "run":
        return `ran ${things(list.length, "command")}`;
      case "web":
        return `used the web ${times(list.length)}`;
      case "map":
        return "looked at the project map";
      case "explore":
        return list.length === 1 ? "explored the codebase" : `explored the codebase ${times(list.length)}`;
      case "recall":
        return "looked up earlier messages";
      case "analyze":
        return "worked with the data in Python";
      case "server_start":
        return `started ${things(list.length, "server")}`;
      case "server_logs":
        return "read the log of a server";
      case "server_stop":
        return `stopped ${things(list.length, "server")}`;
      case "inspect_page":
        return "looked at the page";
      default:
        return `used ${name}`;
    }
  });
  const line = parts.join(", ");
  return line.charAt(0).toUpperCase() + line.slice(1);
}

/** Saved messages as people read them, without the headings that are meant for the model. */
export function readableMessages(saved: string): string {
  const first = saved.search(/^## Turn /m);
  return saved
    .slice(Math.max(0, first))
    .replace(/^## Turn (\d+)$/gm, "## Message $1")
    .replace(/^### User$/gm, "**You**\n")
    .replace(/^### Assistant(?: \(`.*`\))?$/gm, "**Answer**\n")
    .replace(/^### Tool \(`(.*)`\)$/gm, "**Tool: $1**\n");
}

/** Short time for people: "8 s", "1 min 20 s". */
export function formatSeconds(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return `${total} s`;
  const rest = total % 60;
  return `${Math.floor(total / 60)} min${rest ? ` ${rest} s` : ""}`;
}

/** Time for long work, without seconds that nobody needs: "45 s", "12 min", "1 h 12 min". */
export function formatWorked(seconds: number): string {
  if (seconds < 60) return `${Math.floor(seconds)} s`;
  const minutes = Math.floor(seconds / 60);
  const rest = minutes % 60;
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h${rest ? ` ${rest} min` : ""}`;
}

/** Exact time for statistics: "0.42 s", "12.3 s", "2 min 5 s". */
export function formatDuration(ms: number): string {
  const seconds = ms / 1000;
  if (seconds >= 60) return formatSeconds(seconds);
  return `${seconds.toFixed(seconds < 1 ? 2 : 1)} s`;
}

/** Tokens per second, or null when too little was measured. */
export function formatSpeed(tokens: number, ms: number | null | undefined): string | null {
  if (!ms || ms < 1 || tokens < 1) return null;
  const speed = (tokens / ms) * 1000;
  return speed >= 100 ? Math.round(speed).toLocaleString() : speed.toFixed(1);
}

export interface DiffRow {
  kind: "add" | "del" | "same" | "gap";
  line: number | null;
  text: string;
}

/** Read a unified diff into rows with line numbers, without the file headers. */
export function readDiff(diff: string): { added: number; removed: number; rows: DiffRow[] } {
  const rows: DiffRow[] = [];
  let oldLine = 0;
  let newLine = 0;
  let inHunk = false;
  const lines = diff.replace(/\n$/, "").split("\n");
  for (const raw of lines) {
    const hunk = raw.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
    if (hunk) {
      if (inHunk) rows.push({ kind: "gap", line: null, text: "" });
      inHunk = true;
      oldLine = Number(hunk[1]);
      newLine = Number(hunk[2]);
    } else if (!inHunk || raw.startsWith("\\")) {
      continue; // "--- a/x", "+++ b/x" and "\ No newline at end of file"
    } else if (raw.startsWith("+")) {
      rows.push({ kind: "add", line: Math.max(1, newLine++), text: raw.slice(1) });
    } else if (raw.startsWith("-")) {
      rows.push({ kind: "del", line: Math.max(1, oldLine++), text: raw.slice(1) });
    } else {
      rows.push({ kind: "same", line: newLine++, text: raw.slice(1) });
      oldLine += 1;
    }
  }
  return {
    added: rows.filter((r) => r.kind === "add").length,
    removed: rows.filter((r) => r.kind === "del").length,
    rows,
  };
}

const NAME_NOISE_RE = /^(?:a\d+(?:\.\d+)?b|it|qat|gguf|instruct|\d+(?:\.\d+)?bit|q\d\w*)$/i;

/** Readable model name: "google/gemma-4-26b-a4b-qat" becomes "Gemma 4 26B". */
export function modelName(id: string): string {
  const words = (id.split("/").pop() ?? id)
    .replace(/:\d+$/, "")
    .split(/[-_\s]+/)
    .filter((w) => w && !NAME_NOISE_RE.test(w))
    .map((w) =>
      /^\d+(?:\.\d+)?b$/i.test(w)
        ? w.toUpperCase()
        : /^v\d/.test(w)
          ? w
          : w.charAt(0).toUpperCase() + w.slice(1),
    );
  return words.join(" ") || id;
}

const EFFORT_NAMES: Record<string, string> = {
  off: "Off",
  none: "Off",
  on: "On",
  minimal: "Minimal",
  low: "Low",
  medium: "Medium",
  high: "High",
  xhigh: "Extra",
  max: "Max",
  auto: "Auto",
};

export function effortName(level: string): string {
  return EFFORT_NAMES[level] ?? level.charAt(0).toUpperCase() + level.slice(1);
}

/** Group chats the way people look for them: today, yesterday, this week, older. */
export function dayGroup(iso: string, now: Date): string {
  const then = new Date(iso);
  const start = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const days = Math.round((start(now) - start(then)) / 86_400_000);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  if (days < 7) return "This week";
  if (days < 31) return "This month";
  return then.toLocaleDateString(undefined, { month: "long", year: "numeric" });
}
