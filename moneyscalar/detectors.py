"""PART 2d -- nine discrepancy detectors. Insert-only; resolution is a status flip.

Note what is NOT here: a detector for site *drift*. Drift that all resolves to
one site fires nothing. A system that flags everything costs a human more than
one that flags nothing -- knowing what not to escalate is the judgment.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from typing import Callable

from moneyscalar.config import Messiness
from moneyscalar.normalize import is_placeholder


@dataclass(frozen=True)
class LoadView:
    load_key: str
    week: int
    rows: dict[str, list[dict]]   # source -> normalized payloads (LINKED rows only)
    resolved: dict                # site_id, driver_id, ticket_no, confidence, ambiguous, rivals


@dataclass(frozen=True)
class Finding:
    detector: str
    severity: int
    detail: dict
    blocks_gate: bool
    suggested_resolution: str

    @property
    def detail_hash(self) -> str:
        return hashlib.sha256(json.dumps(self.detail, sort_keys=True, default=str).encode()).hexdigest()[:16]


Detector = Callable[[LoadView, Messiness], list[Finding]]


def _weights(v: LoadView) -> dict[str, float]:
    out = {}
    for src, rows in v.rows.items():
        for r in rows:
            if r.get("_weight") is not None:
                out[src] = r["_weight"]
    return out


def _rates(v: LoadView) -> dict[str, float]:
    out = {}
    for src, rows in v.rows.items():
        for r in rows:
            if r.get("_rate") is not None:
                out[src] = r["_rate"]
    return out


# --- 1 ------------------------------------------------------------------------
def site_mismatch(v: LoadView, cfg: Messiness) -> list[Finding]:
    seen: dict[str, str] = {}
    for src, rows in v.rows.items():
        for r in rows:
            if r.get("_site_id"):
                seen[src] = r["_site_id"]
    ids = set(seen.values())
    if len(ids) < 2:
        return []
    return [
        Finding(
            "SITE_MISMATCH", 3, {"by_source": seen}, True,
            "Two sources place this load at two different real sites. Confirm with the carrier.",
        )
    ]


# --- 2 ------------------------------------------------------------------------
def weight_drift(v: LoadView, cfg: Messiness) -> list[Finding]:
    w = _weights(v)
    if len(w) < 2:
        return []
    spread = max(w.values()) - min(w.values())
    if spread <= cfg.weight_tolerance_lbs:
        return []
    return [
        Finding(
            "WEIGHT_DRIFT", 4,
            {"spread_lbs": round(spread, 1), "by_source": {k: round(x, 1) for k, x in w.items()},
             "tolerance_lbs": cfg.weight_tolerance_lbs},
            True,
            f"Scales disagree by {spread:,.0f} lb (tolerance {cfg.weight_tolerance_lbs:,.0f}). Do not bill until reconciled.",
        )
    ]


# --- 3 ------------------------------------------------------------------------
def rate_drift(v: LoadView, cfg: Messiness) -> list[Finding]:
    r = _rates(v)
    if len(r) < 2:
        return []
    lo, hi = min(r.values()), max(r.values())
    if lo <= 0:
        return []
    rel = (hi - lo) / lo
    if rel <= cfg.rate_tolerance_pct:
        return []
    return [
        Finding(
            "RATE_DRIFT", 5,
            {"spread_pct": round(rel * 100, 2), "by_source": {k: round(x, 2) for k, x in r.items()},
             "dollars": round(hi - lo, 2)},
            True,
            f"Billed rate differs from contract by {rel * 100:.1f}% (${hi - lo:,.2f}). Money. Escalate.",
        )
    ]


# --- 4 ------------------------------------------------------------------------
def delivered_date_drift(v: LoadView, cfg: Messiness) -> list[Finding]:
    instants, dates = {}, {}
    for src, rows in v.rows.items():
        for r in rows:
            if r.get("_dt") is None:
                continue
            if src == "OpsSheet":
                dates[src] = r["_dt"].date()   # the hour was lost at the source
            else:
                instants[src] = r["_dt"]
    findings: list[Finding] = []
    if len(instants) >= 2:
        lo, hi = min(instants.values()), max(instants.values())
        hours = (hi - lo).total_seconds() / 3600.0
        if hours > cfg.time_tolerance_hours:
            findings.append(
                Finding(
                    "DELIVERED_DATE_DRIFT", 2,
                    {"spread_hours": round(hours, 2), "tolerance_hours": cfg.time_tolerance_hours},
                    True,
                    f"Delivery timestamps disagree by {hours:.1f}h. Confirm the delivery date.",
                )
            )
    # OpsSheet is compared DATE-to-DATE. Comparing a date-only field to an
    # instant fires on almost everything and turns the detector into a noise machine.
    if dates and instants:
        idates = {d.date() for d in instants.values()}
        odates = set(dates.values())
        if idates.isdisjoint(odates) and min(
            abs((a - b).days) for a in odates for b in idates
        ) > 1:
            findings.append(
                Finding(
                    "DELIVERED_DATE_DRIFT", 2,
                    {"opssheet_date": str(min(odates)), "system_dates": sorted(str(d) for d in idates)},
                    True,
                    "The sheet's delivery DATE differs from the systems' by more than a day.",
                )
            )
    return findings


# --- 5 ------------------------------------------------------------------------
def missing_photo(v: LoadView, cfg: Messiness) -> list[Finding]:
    for r in v.rows.get("DriverSubmission", []):
        if r.get("photo_sha256") and not is_placeholder(r.get("photo_sha256")):
            return []
    return [
        Finding(
            "MISSING_PHOTO", 5, {"reason": "no verified BOL photo"}, True,
            "No bill of lading. Nothing clears without one -- chase the driver.",
        )
    ]


# --- 6 ------------------------------------------------------------------------
def duplicate_source_id(v: LoadView, cfg: Messiness) -> list[Finding]:
    return []  # produced by the ingest tiers, written directly


# --- 7 ------------------------------------------------------------------------
def cleared_not_in_sor(v: LoadView, cfg: Messiness) -> list[Finding]:
    sor = v.rows.get("SystemOfRecord", [])
    if sor:
        return []
    return [
        Finding(
            "CLEARED_NOT_IN_SOR", 5, {"reason": "no SystemOfRecord row for this load"}, False,
            "This load exists everywhere except billing. It would never have been invoiced.",
        )
    ]


# --- 9 ------------------------------------------------------------------------
def ambiguous_driver(v: LoadView, cfg: Messiness) -> list[Finding]:
    cands: set[str] = set()
    full_name_seen = False
    for rows in v.rows.values():
        for r in rows:
            if r.get("_driver_ambiguous"):
                cands |= set(r.get("_driver_candidates") or [])
            if r.get("_driver_id"):
                full_name_seen = True
    if not cands or full_name_seen:
        return []
    return [
        Finding(
            "AMBIGUOUS_DRIVER", 4, {"candidates": sorted(cands)}, True,
            f"'{sorted(cands)}' -- the text cannot tell these drivers apart. Phone the carrier. Do not pick.",
        )
    ]


# --- bonus --------------------------------------------------------------------
REQUIRED = {
    "OpsSheet": ("weight_tons_text", "driver_text", "rate_text"),
    "CarrierExport": ("scale_weight_lbs", "driver_name_text"),
    "SystemOfRecord": ("billed_rate_usd",),
}


def bad_row(v: LoadView, cfg: Messiness) -> list[Finding]:
    bad: dict[str, list[str]] = {}
    for src, fields in REQUIRED.items():
        for r in v.rows.get(src, []):
            miss = [f for f in fields if is_placeholder(r.get(f))]
            if miss:
                bad.setdefault(src, []).extend(miss)
    if not bad:
        return []
    return [
        Finding(
            "BAD_ROW", 3, {"placeholders": {k: sorted(set(x)) for k, x in bad.items()}}, True,
            "A required field is literally 'TBD'. The row is garbage; re-key it at the source.",
        )
    ]


DETECTORS: dict[str, Detector] = {
    "SITE_MISMATCH": site_mismatch,
    "WEIGHT_DRIFT": weight_drift,
    "RATE_DRIFT": rate_drift,
    "DELIVERED_DATE_DRIFT": delivered_date_drift,
    "MISSING_PHOTO": missing_photo,
    "DUPLICATE_SOURCE_ID": duplicate_source_id,
    "CLEARED_NOT_IN_SOR": cleared_not_in_sor,
    "AMBIGUOUS_DRIVER": ambiguous_driver,
    "BAD_ROW": bad_row,
}


# --- 8 (aggregate, load-independent) ------------------------------------------
def sheet_vs_system_count(conn: sqlite3.Connection, week: int, cfg: Messiness) -> list[tuple[str, Finding]]:
    """Per (week, customer): does the sheet's row count match billing's?

    Attached to a synthetic load_key so it lives in the same ledger as everything
    else. Non-blocking -- it is a signal about the *population*, not about any
    one load, and blocking a load on a population-level finding would be a
    category error.
    """
    rows = conn.execute(
        "SELECT l.customer_id,"
        "  SUM(CASE WHEN r.source='OpsSheet' THEN 1 ELSE 0 END),"
        "  SUM(CASE WHEN r.source='SystemOfRecord' THEN 1 ELSE 0 END)"
        " FROM loads l JOIN load_links k ON k.load_key=l.load_key AND k.method NOT LIKE 'HOLD_%'"
        " JOIN raw_rows r ON r.raw_id=k.raw_id"
        " WHERE l.week=? AND l.customer_id IS NOT NULL GROUP BY l.customer_id",
        (week,),
    ).fetchall()
    out = []
    for cust, ops_n, sor_n in rows:
        if ops_n == sor_n:
            continue
        out.append(
            (
                f"AGG-{week}-{cust}",
                Finding(
                    "SHEET_VS_SYSTEM_COUNT", 3,
                    {"customer_id": cust, "opssheet_rows": int(ops_n), "sor_rows": int(sor_n),
                     "delta": int(ops_n) - int(sor_n)},
                    False,
                    f"{cust}: the sheet has {ops_n} rows, billing has {sor_n}. One of them is wrong.",
                ),
            )
        )
    return out


@dataclass
class ReexamineResult:
    opened: int = 0
    resolved_auto: int = 0
    findings: list[Finding] = field(default_factory=list)


def open_finding(conn: sqlite3.Connection, load_key: str, f: Finding, week: int) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO discrepancies"
        " (load_key, detector, detail_hash, severity, detail_json, blocks_gate, suggested,"
        "  opened_week, status) VALUES (?,?,?,?,?,?,?,?, 'OPEN')",
        (
            load_key, f.detector, f.detail_hash, f.severity,
            json.dumps(f.detail, default=str), int(f.blocks_gate), f.suggested_resolution, week,
        ),
    )


def reexamine(conn: sqlite3.Connection, view: LoadView, cfg: Messiness) -> ReexamineResult:
    """Re-run all detectors. New findings INSERT (or no-op on the unique key).
    OPEN findings that no longer fire flip to RESOLVED_AUTO. Nothing is ever
    deleted -- the row IS the audit trail."""
    res = ReexamineResult()
    live: set[tuple[str, str]] = set()
    for name, det in DETECTORS.items():
        for f in det(view, cfg):
            live.add((f.detector, f.detail_hash))
            res.findings.append(f)
            before = conn.total_changes
            open_finding(conn, view.load_key, f, view.week)
            if conn.total_changes > before:
                res.opened += 1

    for row in conn.execute(
        "SELECT disc_id, detector, detail_hash FROM discrepancies WHERE load_key=? AND status='OPEN'",
        (view.load_key,),
    ).fetchall():
        if (row[1], row[2]) not in live and row[1] != "DUPLICATE_SOURCE_ID":
            conn.execute(
                "UPDATE discrepancies SET status='RESOLVED_AUTO', resolved_week=?,"
                " resolution='no longer fires' WHERE disc_id=?",
                (view.week, row[0]),
            )
            res.resolved_auto += 1
    return res
