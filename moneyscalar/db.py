"""Connection + tiny helpers. SQLite `:memory:` by default."""

from __future__ import annotations

import sqlite3
from typing import Any, Iterable

from moneyscalar.schema import DDL


def connect(path: str = ":memory:") -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(DDL)
    return conn


def q(conn: sqlite3.Connection, sql: str, args: Iterable[Any] = ()) -> list[sqlite3.Row]:
    return conn.execute(sql, tuple(args)).fetchall()


def one(conn: sqlite3.Connection, sql: str, args: Iterable[Any] = ()) -> Any:
    row = conn.execute(sql, tuple(args)).fetchone()
    return None if row is None else row[0]


def count(conn: sqlite3.Connection, table: str, where: str = "", args: Iterable[Any] = ()) -> int:
    sql = f"SELECT COUNT(*) FROM {table}"
    if where:
        sql += f" WHERE {where}"
    return int(one(conn, sql, args) or 0)
