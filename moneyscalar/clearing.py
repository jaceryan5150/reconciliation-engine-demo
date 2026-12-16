"""PART 2f -- push cleared loads to the SystemOfRecord ledger. The money line."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone

from moneyscalar.detectors import Finding, open_finding


@dataclass
class ClearResult:
    cleared: int = 0
    amount_usd: float = 0.0
    leaks: int = 0
    leak_usd: float = 0.0


def clear_promoted(conn: sqlite3.Connection, week: int, rates: dict[str, float]) -> ClearResult:
    now = datetime.now(timezone.utc).isoformat()
    res = ClearResult()
    keys = [
        r[0]
        for r in conn.execute("SELECT load_key FROM loads WHERE status='PROMOTED' AND week=?", (week,))
    ]
    for k in keys:
        amt = float(rates.get(k, 0.0))
        conn.execute(
            "INSERT OR REPLACE INTO sor_ledger (load_key, week, cleared_at, amount_usd) VALUES (?,?,?,?)",
            (k, week, now, amt),
        )
        conn.execute("UPDATE loads SET status='CLEARED' WHERE load_key=?", (k,))
        res.cleared += 1
        res.amount_usd += amt

    # CLEARED_NOT_IN_SOR, run over the result. A load we cleared locally that
    # billing has never heard of is revenue that silently never gets invoiced.
    for k in keys:
        n = conn.execute(
            "SELECT COUNT(*) FROM load_links l JOIN raw_rows r ON r.raw_id=l.raw_id"
            " WHERE l.load_key=? AND r.source='SystemOfRecord' AND l.method NOT LIKE 'HOLD_%'",
            (k,),
        ).fetchone()[0]
        if n == 0:
            res.leaks += 1
            res.leak_usd += float(rates.get(k, 0.0))
            open_finding(
                conn, k,
                Finding("CLEARED_NOT_IN_SOR", 5, {"cleared_week": week}, False,
                        "Cleared locally, absent from billing. It would never have been invoiced."),
                week,
            )
    return res
