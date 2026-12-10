"""Summary and receipt formatting helpers."""

from __future__ import annotations

from app.orders import Order


def format_receipt(orders: list[Order]) -> str:
    """Format active (non-cancelled) order totals and average order size."""
    active = [o for o in orders if not o.cancelled]
    total = round(sum(o.total for o in active), 2)
    # Bug 3: ZeroDivisionError when `active` is empty (all orders cancelled or none placed)
    avg = round(total / len(active), 2)
    return f"active={len(active)} total=${total:.2f} avg=${avg:.2f}"
