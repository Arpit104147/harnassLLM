"""Pricing and tax calculations."""

from app.config import BULK_DISCOUNT, BULK_THRESHOLD, TAX_RATE


def line_subtotal(unit_price: float, qty: int) -> float:
    """Compute item subtotal, applying bulk discount at `qty >= BULK_THRESHOLD`."""
    if qty < 0 or unit_price < 0:
        raise ValueError("Price and quantity must be non-negative")
    base = unit_price * qty
    # Bug 1a: strictly `>` misses exact `qty == BULK_THRESHOLD`
    # Bug 1b: adds discount instead of subtracting it
    if qty > BULK_THRESHOLD:
        return round(base * (1.0 + BULK_DISCOUNT), 2)
    return round(base, 2)


def apply_tax(subtotal: float, tax_rate: float = TAX_RATE) -> float:
    """Return total including sales tax rounded to 2 decimals."""
    if subtotal < 0:
        raise ValueError("Subtotal cannot be negative")
    return round(subtotal * (1.0 + tax_rate), 2)
