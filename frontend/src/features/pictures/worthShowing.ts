/**
 * Decide whether the "Show it" picture button makes sense for an assistant answer.
 * Hides it on short/trivial replies, command-only answers, yes/no replies,
 * or replies that already contain a visual picture/chart/formula block.
 */

const ALREADY_VISUAL_RE = /```(?:picture|chart|flow|graph|tree|sequence|sort|timeline|plot|svg|mermaid)\b/i;
const SHELL_BLOCK_RE = /```(?:bash|sh|shell|zsh|console|terminal)\b/gi;
const TRIVIAL_RE = /^(?:ok|okay|sure|yes|no|yep|nope|done|thanks|thank you|you'?re welcome|got it|understood|no problem|all set)[.!]?$/i;

export function worthShowing(answer: string, question?: string): boolean {
  const trimmed = answer.trim();
  if (!trimmed) return false;
  if (ALREADY_VISUAL_RE.test(trimmed)) return false;
  if (TRIVIAL_RE.test(trimmed)) return false;
  if (trimmed.length < 140) return false;

  // Hide if the reply is predominantly shell command blocks + short explanation
  const withoutShell = trimmed.replace(SHELL_BLOCK_RE, "```bash").replace(/```bash[\s\S]*?```/g, "").trim();
  if (trimmed.includes("```") && withoutShell.length < 90) return false;

  // Hide on yes/no confirmation questions with brief answers
  if (question && /^(?:is|are|can|could|does|do|did|will|would|should|has|have)\b/i.test(question.trim())) {
    if (/^(?:yes|no)\b/i.test(trimmed) && trimmed.length < 260) return false;
  }

  return true;
}
