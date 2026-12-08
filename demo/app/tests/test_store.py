from shopcart.store import connect, orders_for, save_order


def test_round_trip():
    conn = connect()
    save_order(conn, "ana", 12.5)
    assert orders_for(conn, "ana") == [(1, 12.5)]
