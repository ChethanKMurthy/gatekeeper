"""Prices, discounts and tax."""

from __future__ import annotations

BULK_THRESHOLD = 10
BULK_DISCOUNT = 0.1
TAX_RATES = {"US": 0.07, "DE": 0.19, "IN": 0.18}


def _round_cents(amount: float) -> float:
    return round(amount + 1e-9, 2)


def line_total(unit_price: float, quantity: int) -> float:
    """Price for one order line, with the bulk discount from BULK_THRESHOLD units."""
    total = unit_price * quantity
    if quantity >= BULK_THRESHOLD:
        total *= 1 - BULK_DISCOUNT
    return _round_cents(total)


def with_tax(amount: float, country: str) -> float:
    rate = TAX_RATES.get(country, 0.0)
    return _round_cents(amount * (1 + rate))


def format_price(amount: float, currency: str = "USD") -> str:
    symbol = {"USD": "$", "EUR": "€", "INR": "₹"}.get(currency, currency + " ")
    return f"{symbol}{amount:,.2f}"
