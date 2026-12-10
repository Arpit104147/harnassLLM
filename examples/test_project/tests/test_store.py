"""Verification suite for the test_project Store package."""

import pytest

from app.cli import format_receipt
from app.orders import OrderNotFoundError, StoreService
from app.pricing import apply_tax, line_subtotal


def test_negative_inputs_rejected() -> None:
    with pytest.raises(ValueError):
        line_subtotal(10.0, -1)
    with pytest.raises(ValueError):
        apply_tax(-5.0)


def test_single_item_tax() -> None:
    assert apply_tax(100.0, tax_rate=0.08) == 108.00


def test_bulk_discount_applies_at_threshold_and_reduces_price() -> None:
    # 5 items * $10.00 with 10% bulk discount => $45.00
    assert line_subtotal(10.0, 5) == 45.00
    # 6 items * $10.00 with 10% bulk discount => $54.00
    assert line_subtotal(10.0, 6) == 54.00


def test_cancel_order_restores_inventory() -> None:
    svc = StoreService(inventory={"widget": 10}, prices={"widget": 20.0})
    order = svc.place_order("ord-1", "widget", 5)
    assert svc.inventory["widget"] == 5
    assert order.total == 97.20  # 5 * 20 = 100 -> -10% = 90 -> +8% tax = 97.20

    cancelled = svc.cancel_order("ord-1")
    assert cancelled.cancelled is True
    assert svc.inventory["widget"] == 10


def test_cancel_missing_order_raises_custom_error() -> None:
    svc = StoreService(inventory={"widget": 5}, prices={"widget": 10.0})
    with pytest.raises(OrderNotFoundError):
        svc.cancel_order("does-not-exist")


def test_format_receipt_handles_empty_or_cancelled_orders() -> None:
    svc = StoreService(inventory={"widget": 5}, prices={"widget": 10.0})
    order = svc.place_order("ord-1", "widget", 2)
    svc.cancel_order("ord-1")
    assert format_receipt([order]) == "active=0 total=$0.00 avg=$0.00"
