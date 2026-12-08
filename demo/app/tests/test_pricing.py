from shopcart.pricing import format_price, line_total, with_tax


def test_bulk_discount_starts_at_threshold():
    assert line_total(2.0, 10) == 18.0
    assert line_total(2.0, 9) == 18.0 * 1.0


def test_tax():
    assert with_tax(100.0, "DE") == 119.0
    assert with_tax(100.0, "XX") == 100.0


def test_format_price():
    assert format_price(1234.5) == "$1,234.50"
    assert format_price(3, "EUR") == "€3.00"
