"""Order totals and receipts."""

from __future__ import annotations

from dataclasses import dataclass

from shopcart.pricing import format_price, line_total, with_tax


@dataclass(frozen=True)
class Line:
    sku: str
    unit_price: float
    quantity: int


def order_total(lines: list[Line], country: str) -> float:
    subtotal = sum(line_total(line.unit_price, line.quantity) for line in lines)
    return with_tax(subtotal, country)


def receipt(lines: list[Line], country: str, currency: str = "USD") -> str:
    rows = [f"{line.sku} x{line.quantity}: {format_price(line_total(line.unit_price, line.quantity), currency)}"
            for line in lines]
    rows.append(f"TOTAL: {format_price(order_total(lines, country), currency)}")
    return "\n".join(rows)
