import { type ReactNode, useId } from "react";

/**
 * One setting: its name at the left, its control at the right, or below the name when it is `wide`.
 * A function as child gets the ids that tie a field to its name and hint.
 */
export function SettingRow({
  name,
  hint,
  wide = false,
  children,
}: {
  name: ReactNode;
  hint?: ReactNode;
  wide?: boolean;
  children: ReactNode | ((id: string, hintId?: string) => ReactNode);
}) {
  const id = useId();
  const hintId = hint ? `${id}-hint` : undefined;
  const tied = typeof children === "function";
  return (
    <div className={`setting-row ${wide ? "wide" : ""}`}>
      <div className="setting-name">
        {tied ? <label htmlFor={id}>{name}</label> : <span>{name}</span>}
        {hint && <small id={hintId}>{hint}</small>}
      </div>
      <div className="setting-control">{tied ? children(id, hintId) : children}</div>
    </div>
  );
}
