"""One week of the reconciliation loop, end to end."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone

from moneyscalar import aliases, clearing, detectors, gate, identity, ingest, review
from moneyscalar.config import MAX_RESOLVE_PASSES, RESOLVE_ORDER, Messiness
from moneyscalar.detectors import Finding, LoadView, open_finding
from moneyscalar.identity import EntityResolver, LoadIndex
from moneyscalar.normalize import (
    driver_key,
    norm_site,
    norm_ticket,
    ocr_class_key,
    parse_dt,
    parse_money,
    parse_weight,
)

_WEIGHT_FIELD = {
    "ShipperFeed": "planned_weight_lbs",
    "CarrierExport": "scale_weight_lbs",
    "SystemOfRecord": "billed_weight_lbs",
    "OpsSheet": "weight_tons_text",
}
_DATE_FIELD = {
    "ShipperFeed": "delivered_at_text",
    "CarrierExport": "delivered_at_text",
    "DriverSubmission": "submitted_at_text",
    "SystemOfRecord": "billed_at_text",
    "OpsSheet": "date_text",
}
_TICKET_FIELD = {
    "DriverSubmission": "ticket_no_text",
    "SystemOfRecord": "ticket_no_text",
    "OpsSheet": "ticket_text",
}
_DRIVER_FIELD = {"CarrierExport": "driver_name_text", "DriverSubmission": "driver_name_text", "OpsSheet": "driver_text"}
_RATE_FIELD = {"ShipperFeed": "rate_usd", "SystemOfRecord": "billed_rate_usd", "OpsSheet": "rate_text"}


@dataclass
class WeekResult:
    week: int
    loads_total: int = 0
    promoted: int = 0
    cleared: int = 0
    held: int = 0
    human_touches: int = 0
    aliases_total: int = 0
    aliases_learned: int = 0
    self_healed: int = 0
    escalated: int = 0
    cleared_usd: float = 0.0
    ingest: dict[str, ingest.IngestResult] = field(default_factory=dict)
    clear: clearing.ClearResult = field(default_factory=clearing.ClearResult)


def _enrich(source: str, payload: dict, er: EntityResolver) -> dict:
    r = dict(payload)
    r["_source"] = source
    r["_site_norm"] = norm_site(payload.get("site_text")) if "site_text" in payload else ""
    r["_dt"] = parse_dt(payload.get(_DATE_FIELD.get(source, "")), source)
    wf = _WEIGHT_FIELD.get(source)
    r["_weight"] = parse_weight(payload.get(wf), source) if wf else None
    rf = _RATE_FIELD.get(source)
    r["_rate"] = parse_money(payload.get(rf)) if rf else None
    tf = _TICKET_FIELD.get(source)
    r["_ticket_norm"] = norm_ticket(payload.get(tf)) if tf else ""
    r["_ticket_ocr"] = ocr_class_key(payload.get(tf)) if tf else ""
    r["_customer"] = payload.get("customer_code")

    sr = er.site(payload.get("site_text"), source) if "site_text" in payload else identity.SiteResolution(None, "UNRESOLVED", 0.0)
    r["_site_id"] = sr.site_id
    r["_site_res"] = sr

    df = _DRIVER_FIELD.get(source)
    dr = er.driver(payload.get(df), source) if df else identity.DriverResolution(None, "UNRESOLVED", [])
    r["_driver_id"] = dr.driver_id
    r["_driver_res"] = dr
    r["_driver_ambiguous"] = dr.method == "AMBIGUOUS"
    r["_driver_candidates"] = dr.candidates
    r["_truck"] = payload.get("truck_text")
    return r


def _new_load(conn: sqlite3.Connection, idx: LoadIndex, row: dict, week: int, site_canon: dict[str, str]) -> dict:
    n = len(idx.loads)
    key = f"LK-{week:02d}-{n:06d}"
    now = datetime.now(timezone.utc).isoformat()
    load = {
        "load_key": key,
        "week": week,
        "site_id": row.get("_site_id"),
        "site_canon_norm": norm_site(site_canon.get(row["_site_id"], "")) if row.get("_site_id") else "",
        "driver_id": row.get("_driver_id"),
        "truck_id": row.get("_truck"),
        "customer_id": row.get("_customer"),
        "ticket_norm": row.get("_ticket_norm", ""),
        "ticket_ocr": row.get("_ticket_ocr", ""),
        "dt": row.get("_dt"),
        "dt_min": row.get("_dt"),
        "dt_max": row.get("_dt"),
        "weight": row.get("_weight"),
        "confidence": 1.0,
        "ambiguous": False,
    }
    conn.execute(
        "INSERT INTO loads (load_key, week, status, site_id, driver_id, truck_id, customer_id,"
        " ticket_no, confidence, ambiguous, first_seen, last_touched)"
        " VALUES (?,?,'OPEN',?,?,?,?,?,?,0,?,?)",
        (key, week, load["site_id"], load["driver_id"], load["truck_id"], load["customer_id"],
         load["ticket_norm"] or None, 1.0, now, now),
    )
    idx.add(load)
    return load


def _absorb(load: dict, row: dict, site_canon: dict[str, str]) -> None:
    """A linked row contributes any identity field the load does not yet have."""
    if not load.get("site_id") and row.get("_site_id"):
        load["site_id"] = row["_site_id"]
        load["site_canon_norm"] = norm_site(site_canon.get(row["_site_id"], ""))
    if not load.get("driver_id") and row.get("_driver_id"):
        load["driver_id"] = row["_driver_id"]
    if not load.get("customer_id") and row.get("_customer"):
        load["customer_id"] = row["_customer"]
    if not load.get("ticket_norm") and row.get("_ticket_norm"):
        load["ticket_norm"] = row["_ticket_norm"]
        load["ticket_ocr"] = row["_ticket_ocr"]
    if load.get("weight") is None and row.get("_weight") is not None:
        load["weight"] = row["_weight"]
    dt = row.get("_dt")
    if dt is not None:
        # The load's time is the INTERVAL its sources span, not whichever one
        # happened to arrive first. Billing lags; cab clocks skew; the shipper
        # stamps the real instant. All three are "the" delivery time.
        load["dt"] = load["dt"] or dt
        load["dt_min"] = dt if load.get("dt_min") is None else min(load["dt_min"], dt)
        load["dt_max"] = dt if load.get("dt_max") is None else max(load["dt_max"], dt)


def run_week(
    conn: sqlite3.Connection,
    cfg: Messiness,
    week: int,
    frames: dict,
    reimport_df,
    site_canon: dict[str, str],
    reimport_weeks: tuple[int, ...] = (2,),
) -> WeekResult:
    res = WeekResult(week=week)

    # --- ingest --------------------------------------------------------------
    for src in RESOLVE_ORDER:
        res.ingest[src] = ingest.ingest_batch(conn, src, frames.get(src), f"{src}-w{week}", week, cfg)
    if week in reimport_weeks and reimport_df is not None and not reimport_df.empty:
        res.ingest["CarrierExport-REIMPORT"] = ingest.ingest_batch(
            conn, "CarrierExport", reimport_df, f"RE-IMPORT-w{week}", week, cfg
        )

    # --- resolve -------------------------------------------------------------
    er = EntityResolver(conn, site_canon)
    idx = LoadIndex()
    links: list[tuple[str, int, str, float]] = []
    hold_rows: list[tuple[str, int, float]] = []
    hard_keyed: set[str] = set()
    row_by_load: dict[str, list[dict]] = {}
    explain: dict[int, list[str]] = {}

    pending: list[tuple[str, int, dict]] = []
    for src in RESOLVE_ORDER:
        for raw_id, pj in conn.execute(
            "SELECT raw_id, payload_json FROM raw_rows WHERE source=? AND week=? ORDER BY raw_id",
            (src, week),
        ).fetchall():
            pending.append((src, raw_id, json.loads(pj)))

    held: dict[int, tuple[str, dict, identity.Resolution]] = {}

    for _pass in range(MAX_RESOLVE_PASSES):
        deferred: list[tuple[str, int, dict]] = []
        progress = False
        for src, raw_id, pj in pending:
            row = _enrich(src, pj, er)
            r = identity.resolve(idx, src, row, row["_site_res"], row["_driver_res"], cfg)
            explain[raw_id] = r.rule_chain

            if r.method in ("AMBIGUOUS", "UNVERIFIED_SURFACE"):
                # Defer. On a later pass the loads know more about themselves --
                # CarrierExport will have told this load what site it is at -- and
                # the row that could not be placed may become placeable. Resolution
                # runs to a fixpoint; a single ordered sweep is not enough.
                held[raw_id] = (src, row, r)
                if _pass + 1 < MAX_RESOLVE_PASSES:
                    deferred.append((src, raw_id, pj))
                continue

            held.pop(raw_id, None)
            if r.method == "NEW":
                load = _new_load(conn, idx, row, week, site_canon)
                idx.mark_source(load["load_key"], src)
                links.append((load["load_key"], raw_id, "NEW", 1.0))
                row_by_load.setdefault(load["load_key"], []).append(row)
                progress = True
                continue

            load = idx.loads[r.load_key]
            idx.mark_source(load["load_key"], src)
            _absorb(load, row, site_canon)
            load["confidence"] = min(load["confidence"], r.confidence)
            idx.reindex(load)
            links.append((load["load_key"], raw_id, r.method, r.confidence))
            row_by_load.setdefault(load["load_key"], []).append(row)
            if r.method in ("TICKET_EXACT", "TICKET_OCR"):
                hard_keyed.add(load["load_key"])
            progress = True

        pending = deferred
        if not pending or not progress:
            break

    # Whatever is still held after the fixpoint is a genuine hold. Attach it as a
    # HOLD_CANDIDATE: the row contributes NO data to the load, but the touch lands
    # on the load a human would actually open. The link method records WHY we
    # held, and only an UNVERIFIED_SURFACE hold is safe to learn from.
    for raw_id, (src, row, r) in held.items():
        rivals = [k for k, _ in r.rivals if k in idx.loads]
        if not rivals:
            load = _new_load(conn, idx, row, week, site_canon)
            idx.mark_source(load["load_key"], src)
            links.append((load["load_key"], raw_id, "NEW", 1.0))
            row_by_load.setdefault(load["load_key"], []).append(row)
            continue
        # Taint EVERY plausible home, not just the best one. An unplaced row is
        # an open question about all of them, and none may clear while it stands.
        for lk in rivals:
            idx.loads[lk]["ambiguous"] = True
        links.append((rivals[0], raw_id, f"HOLD_{r.method}", r.confidence))

    # AUTO learn-back, as a SECOND pass. A hard key (a ticket) proved the load's
    # identity; the load now knows its site; therefore any unregistered site
    # spelling sitting on a ticket-linked row of that load is a known alias --
    # witnessed, not guessed. Running this inline during resolution would be a
    # bug: at the moment a ticket-bearing row links, the load has not yet met the
    # source that names its site, so there is nothing to learn against.
    for lk, rows in row_by_load.items():
        if lk not in hard_keyed:
            continue
        site_id = idx.loads[lk].get("site_id")
        if not site_id:
            continue
        for row in rows:
            surf = row.get("_site_norm")
            if surf and not aliases.lookup(conn, "site", surf, row["_source"]):
                aliases.learn(conn, "site", surf, site_id, None, "AUTO", week)

    conn.executemany(
        "INSERT OR IGNORE INTO load_links (load_key, raw_id, method, score) VALUES (?,?,?,?)", links
    )
    for lk, ld in idx.loads.items():
        conn.execute(
            "UPDATE loads SET site_id=?, driver_id=?, customer_id=?, ticket_no=?, confidence=?,"
            " ambiguous=? WHERE load_key=?",
            (ld["site_id"], ld["driver_id"], ld["customer_id"], ld["ticket_norm"] or None,
             ld["confidence"], int(bool(ld["ambiguous"])), lk),
        )

    # --- dedupe findings -----------------------------------------------------
    ce = res.ingest.get("CarrierExport-REIMPORT")
    if ce:
        if ce.skipped_same_content:
            open_finding(
                conn, f"AGG-{week}-REIMPORT",
                Finding("DUPLICATE_SOURCE_ID", 2,
                        {"tier": "content_hash", "rows": ce.skipped_same_content}, False,
                        "Byte-identical re-export absorbed silently. No action."),
                week,
            )
        if ce.near_dup_flagged:
            open_finding(
                conn, f"AGG-{week}-REIMPORT",
                Finding("DUPLICATE_SOURCE_ID", 3,
                        {"tier": "near_dup", "rows": ce.near_dup_flagged}, False,
                        "Perturbed re-export: new ids, changed fields, same business tuple. NOT linked, NOT billed twice."),
                week,
            )

    # --- detect --------------------------------------------------------------
    views: dict[str, LoadView] = {}
    for lk, ld in idx.loads.items():
        v = LoadView(
            load_key=lk,
            week=week,
            rows=_group(row_by_load.get(lk, [])),
            resolved={
                "site_id": ld["site_id"], "driver_id": ld["driver_id"],
                "ticket_no": ld["ticket_norm"], "confidence": ld["confidence"],
                "ambiguous": ld["ambiguous"],
            },
        )
        views[lk] = v
        rr = detectors.reexamine(conn, v, cfg)
        res.self_healed += rr.resolved_auto

    for agg_key, f in detectors.sheet_vs_system_count(conn, week, cfg):
        open_finding(conn, agg_key, f, week)

    # --- gate ----------------------------------------------------------------
    for lk, v in views.items():
        gr = gate.evaluate(conn, v, cfg)
        if gate.promote(conn, gr, week):
            res.promoted += 1
        else:
            res.held += 1

    res.loads_total = len(idx.loads)
    res.human_touches = int(
        conn.execute("SELECT COUNT(*) FROM human_touches WHERE week=?", (week,)).fetchone()[0]
    )

    # --- clear ---------------------------------------------------------------
    rates: dict[str, float] = {}
    for lk, v in views.items():
        sor = v.rows.get("SystemOfRecord", [])
        if sor and sor[0].get("_rate") is not None:
            rates[lk] = sor[0]["_rate"]
        else:
            sf = v.rows.get("ShipperFeed", [])
            rates[lk] = sf[0]["_rate"] if sf and sf[0].get("_rate") is not None else 0.0
    res.clear = clearing.clear_promoted(conn, week, rates)
    res.cleared = res.clear.cleared
    res.cleared_usd = res.clear.amount_usd

    # --- review + learn-back -------------------------------------------------
    decisions = review.review_held(conn, week, cfg, site_canon)
    res.escalated = sum(1 for d in decisions if d.action == "ESCALATE")
    res.aliases_total = aliases.total(conn)
    res.aliases_learned = aliases.learned_in_week(conn, week)
    conn.commit()
    return res


def _group(rows: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in rows:
        out.setdefault(r["_source"], []).append(r)
    return out
