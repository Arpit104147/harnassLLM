/** Path normalization and display helpers for isolated multi-workspace navigation. */

export function normalizeWorkspacePath(raw: string): string {
  const cleaned = raw.trim().replace(/\\/g, "/");
  if (!cleaned) return "";
  if (cleaned === "/") return "/";
  return cleaned.replace(/\/+$/, "");
}

export function sameWorkspace(a?: string | null, b?: string | null): boolean {
  const na = normalizeWorkspacePath(a || "");
  const nb = normalizeWorkspacePath(b || "");
  return Boolean(na && nb && na === nb);
}

export function workspaceDisplayName(raw: string): string {
  const norm = normalizeWorkspacePath(raw);
  if (!norm || norm === ".") return "Workspace";
  if (norm === "/") return "/";
  const idx = norm.lastIndexOf("/");
  return idx >= 0 ? norm.slice(idx + 1) || norm : norm;
}

export function workspaceParentPath(raw: string): string {
  const norm = normalizeWorkspacePath(raw);
  const idx = norm.lastIndexOf("/");
  if (idx <= 0) return norm;
  return norm.slice(0, idx);
}
