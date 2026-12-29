import { AlertTriangle, CheckCircle2, ChevronDown, CircleDashed, RefreshCw, ShieldCheck, Sparkles } from "lucide-react";
import type { DividerEntry } from "../../state/timeline";

const ICONS = { pass: CheckCircle2, fail: AlertTriangle, open: CircleDashed, craft: Sparkles, circle: RefreshCw, verify: ShieldCheck };

/** One line of the app between two answers: what its own look at the work has found. */
export function CheckLine({ entry }: { entry: DividerEntry }) {
  const tone = entry.tone ?? "verify";
  const Icon = ICONS[tone];
  const pill = (
    <span className={`verify-pill ${tone}`}>
      <Icon size={12} aria-hidden="true" />
      <span>{entry.text}</span>
      {entry.detail && <ChevronDown className="chevron" size={12} aria-hidden="true" />}
    </span>
  );
  if (!entry.detail) return <div className="divider verify-divider">{pill}</div>;
  return (
    <details className="check-line">
      <summary className="divider verify-divider">{pill}</summary>
      <div className="check-detail">{entry.detail}</div>
    </details>
  );
}
