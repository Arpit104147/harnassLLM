/** What the model does. "off" also covers a model that sleeps until the next message. */
export type ModelState = "off" | "loading" | "ready" | "busy";

/**
 * The logo, which is also a sign: its orange core stands for the model. The core is hollow without a model,
 * fills up while one loads, and beats while it works.
 */
export function BrandMark({ state, share = 0, title }: { state: ModelState; share?: number; title: string }) {
  return (
    <span className={`brand-mark ${state}`} role="img" aria-label={title} title={title}>
      <svg viewBox="0 0 64 64" aria-hidden="true">
        <path d="M24 8H8v48h16v-9h-7V17h7zM40 8h16v48H40v-9h7V17h-7z" />
        <rect className="core-edge" x="25" y="25" width="14" height="14" />
        <rect
          className="core-fill"
          x="24"
          y="24"
          width="16"
          height="16"
          style={state === "loading" ? { transform: `scaleY(${Math.min(1, Math.max(0.08, share))})` } : undefined}
        />
      </svg>
    </span>
  );
}
