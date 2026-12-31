import type { TimelineEntry } from "../state/timeline";
import { describeTool, modelName } from "./describe";

/** The conversation as a Markdown document. */
export function chatToMarkdown(title: string, timeline: TimelineEntry[]): string {
  const parts = [`# ${title}`];
  for (const entry of timeline) {
    if (entry.kind === "divider") {
      parts.push("---", `*${entry.text}*`);
    } else if (entry.kind === "user") {
      parts.push("## You", ...entry.attachments.map((a) => `Attached: ${a.name}`), entry.text);
    } else {
      parts.push(entry.agents ? "## Agents" : entry.modelId ? `## ${modelName(entry.modelId)}` : "## Answer");
      if (entry.agents?.goal) parts.push(`Goal: ${entry.agents.goal}`);
      for (const part of entry.parts) {
        if (part.kind === "text") parts.push(part.text.trim());
        if (part.kind === "tools") parts.push(part.items.map((i) => `- ${describeTool(i)}`).join("\n"));
      }
      if (entry.error) parts.push(`Error: ${entry.error}`);
    }
  }
  return `${parts.filter(Boolean).join("\n\n")}\n`;
}

export function saveTextFile(name: string, text: string, type = "text/markdown;charset=utf-8"): void {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  URL.revokeObjectURL(url);
}
