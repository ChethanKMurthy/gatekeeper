from shopcart.orders import Line, order_total, receipt


def test_order_total():
    assert order_total([Line("a", 2.0, 10), Line("b", 5.0, 1)], "US") == 24.61


def test_receipt():
    text = receipt([Line("a", 1.0, 2)], "US")
    assert text.splitlines()[-1] == "TOTAL: $2.14"
