import { type CSSProperties, type RefObject, useLayoutEffect, useState } from "react";

const GAP = 4;
const EDGE = 8;

/**
 * Where to put a list or a note that lies over everything, next to the element that opened it. It
 * ends at the same right edge, opens upwards where there is no room below, and is never cut off by
 * a part that scrolls. `onAway` is called when that part moves.
 */
export function useFloating(
  anchor: RefObject<HTMLElement | null>,
  floating: RefObject<HTMLElement | null>,
  open: boolean,
  onAway: () => void,
  anchorKey?: string | number | null,
): CSSProperties {
  const [style, setStyle] = useState<CSSProperties>({ opacity: 0 });
  useLayoutEffect(() => {
    if (!open || !anchor.current || !floating.current) return;
    const at = anchor.current.getBoundingClientRect();
    const height = floating.current.offsetHeight;
    const view = document.documentElement;
    const below = view.clientHeight - at.bottom - GAP - EDGE;
    const above = at.top - GAP - EDGE;
    const up = height > below && above > below;
    const right = Math.max(EDGE, view.clientWidth - at.right);
    setStyle({
      right: Math.min(right, Math.max(EDGE, view.clientWidth - floating.current.offsetWidth - EDGE)),
      maxHeight: up ? above : below,
      ...(up ? { bottom: view.clientHeight - at.top + GAP } : { top: at.bottom + GAP }),
    });
    // A scroll event also arrives a moment after whatever made room for the click, so look
    // whether the element really moved
    const moved = () => {
      const now = anchor.current?.getBoundingClientRect();
      if (!now || Math.abs(now.top - at.top) > 1 || Math.abs(now.left - at.left) > 1) onAway();
    };
    window.addEventListener("scroll", moved, true);
    window.addEventListener("resize", onAway);
    return () => {
      window.removeEventListener("scroll", moved, true);
      window.removeEventListener("resize", onAway);
      setStyle({ opacity: 0 });
    };
  }, [open, anchorKey]);
  return style;
}
