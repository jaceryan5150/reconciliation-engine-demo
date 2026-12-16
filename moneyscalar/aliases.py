"""PART 2c -- the alias registry. THE learning surface.

The registry starts with nothing but the canonical surface per entity. Every
drifted spelling must be *earned*: either witnessed by a hard key (a ticket
proved the identity, so the unresolved spelling on that row is now known), or
taught by a human who paid a touch for it.

The convergence guarantee: once ("site", "norht ridge 4") -> SITE-014 is in the
registry, that disagreement can never cost another human touch, at any volume,
forever. That is the mechanism's version of "a person learns it, and then leaves".
"""

from __future__ import annotations

import sqlite3

from moneyscalar.normalize import driver_key, norm_site


def seed(
    conn: sqlite3.Connection,
    sites: dict[str, str],
    drivers: dict[str, str],
    week: int = 0,
) -> None:
    """Only the canonical surface per entity. Every variant must be earned."""
    rows = [("site", norm_site(name), sid, "*", "SEED", week) for sid, name in sites.items()]
    rows += [
        ("driver", driver_key(name), did, "*", "SEED", week) for did, name in drivers.items()
    ]
    conn.executemany(
        "INSERT OR IGNORE INTO aliases (kind, surface, entity_id, source, origin, learned_week)"
        " VALUES (?,?,?,?,?,?)",
        rows,
    )


def lookup(conn: sqlite3.Connection, kind: str, surface: str, source: str | None) -> list[str]:
    """All entity_ids this surface maps to. >1 means genuinely ambiguous."""
    if not surface:
        return []
    rows = conn.execute(
        "SELECT entity_id, source FROM aliases WHERE kind=? AND surface=? AND source IN ('*', ?)",
        (kind, surface, source or "*"),
    ).fetchall()
    if not rows:
        return []
    scoped = [r[0] for r in rows if r[1] == source]
    if scoped:
        return sorted(set(scoped))
    return sorted({r[0] for r in rows})


def bump(conn: sqlite3.Connection, kind: str, surface: str) -> None:
    conn.execute(
        "UPDATE aliases SET hit_count = hit_count + 1 WHERE kind=? AND surface=?", (kind, surface)
    )


def learn(
    conn: sqlite3.Connection,
    kind: str,
    surface: str,
    entity_id: str,
    source: str | None,
    origin: str,
    week: int,
) -> int | None:
    if not surface or not entity_id:
        return None
    src = source or "*"
    cur = conn.execute(
        "INSERT OR IGNORE INTO aliases (kind, surface, entity_id, source, origin, learned_week)"
        " VALUES (?,?,?,?,?,?)",
        (kind, surface, entity_id, src, origin, week),
    )
    if cur.rowcount:
        return int(cur.lastrowid)
    row = conn.execute(
        "SELECT alias_id FROM aliases WHERE kind=? AND surface=? AND entity_id=? AND source=?",
        (kind, surface, entity_id, src),
    ).fetchone()
    return int(row[0]) if row else None


def total(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM aliases").fetchone()[0])


def learned_in_week(conn: sqlite3.Connection, week: int) -> int:
    return int(
        conn.execute(
            "SELECT COUNT(*) FROM aliases WHERE learned_week=? AND origin<>'SEED'", (week,)
        ).fetchone()[0]
    )


def by_origin(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        r[0]: r[1]
        for r in conn.execute("SELECT origin, COUNT(*) FROM aliases GROUP BY origin").fetchall()
    }
