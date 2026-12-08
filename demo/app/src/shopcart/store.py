"""Order storage on SQLite."""

from __future__ import annotations

import sqlite3


def connect(path: str = ":memory:") -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY, customer TEXT, total REAL)")
    return conn


def save_order(conn: sqlite3.Connection, customer: str, total: float) -> int:
    cur = conn.execute("INSERT INTO orders (customer, total) VALUES (?, ?)", (customer, total))
    conn.commit()
    return int(cur.lastrowid or 0)


def orders_for(conn: sqlite3.Connection, customer: str) -> list[tuple[int, float]]:
    rows = conn.execute("SELECT id, total FROM orders WHERE customer = ?", (customer,)).fetchall()
    return [(int(r[0]), float(r[1])) for r in rows]
