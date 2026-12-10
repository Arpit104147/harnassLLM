"""Order placement, cancellation, and inventory tracking."""

from __future__ import annotations

from dataclasses import dataclass

from app.pricing import apply_tax, line_subtotal


class OrderNotFoundError(LookupError):
    """Raised when referencing an unknown order ID."""


@dataclass
class Order:
    order_id: str
    sku: str
    qty: int
    total: float
    cancelled: bool = False


class StoreService:
    """Manages product stock and order lifecycle."""

    def __init__(self, inventory: dict[str, int], prices: dict[str, float]) -> None:
        self.inventory = dict(inventory)
        self.prices = dict(prices)
        self.orders: dict[str, Order] = {}

    def place_order(self, order_id: str, sku: str, qty: int) -> Order:
        if qty <= 0:
            raise ValueError("Order quantity must be positive")
        available = self.inventory.get(sku, 0)
        if available < qty:
            raise ValueError(f"Insufficient stock for {sku}: have {available}, need {qty}")

        self.inventory[sku] = available - qty
        subtotal = line_subtotal(self.prices[sku], qty)
        total = apply_tax(subtotal)
        order = Order(order_id=order_id, sku=sku, qty=qty, total=total)
        self.orders[order_id] = order
        return order

    def cancel_order(self, order_id: str) -> Order:
        # Bug 2a: raises KeyError instead of OrderNotFoundError
        order = self.orders[order_id]
        if order.cancelled:
            return order
        order.cancelled = True
        # Bug 2b: forgets to restore `qty` back into `self.inventory[order.sku]`
        return order
