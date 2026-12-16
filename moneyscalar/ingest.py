"""PART 2a -- idempotent ingestion. Three-tier dedupe.

Tier 1 (source, source_id) catches a re-run. Tier 2 (content fingerprint)
catches a clean re-import under fresh ids. Tier 3 (near-dup tuple key) catches
the *perturbed* re-export -- the realistic case -- and is the one dedupe path
that is allowed to be uncertain. It flags rather than guesses.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone

import pandas as pd

from moneyscalar.config import NOISE_FIELDS, Messiness
from moneyscalar.normalize import (
    driver_key,
    norm_site,
    ocr_class_key,
    parse_dt,
    parse_weight,
)


@dataclass
class IngestResult:
    source: str
    accepted: int = 0
    skipped_same_id: int = 0
    skipped_same_content: int = 0
    near_dup_flagged: int = 0
    near_dup_rows: list[dict] = field(default_factory=list)


def content_fingerprint(source: str, payload: dict) -> str:
    noise = NOISE_FIELDS.get(source, frozenset()) | {"ingested_at"}
    biz = {k: str(v).strip().casefold() for k, v in sorted(payload.items()) if k not in noise}
    return hashlib.sha256(json.dumps(biz, sort_keys=True).encode()).hexdigest()


def dup_key(source: str, payload: dict) -> str:
    """Business tuple key for near-dup detection.

    Deliberately *specific*: site + driver + ticket-class + timestamp + a coarse
    weight bucket. A loose key (site + day + weight) collides between genuinely
    different loads at scale, and a false near-dup silently drops a real row --
    which is exactly how a reconciliation engine ends up promoting a load whose
    disagreeing source it threw away.
    """
    site = norm_site(payload.get("site_text"))
    driver = driver_key(payload.get("driver_name_text") or payload.get("driver_text"))
    ticket = ocr_class_key(payload.get("ticket_no_text") or payload.get("ticket_text"))
    dtxt = (
        payload.get("delivered_at_text")
        or payload.get("submitted_at_text")
        or payload.get("billed_at_text")
        or payload.get("date_text")
    )
    dt = parse_dt(dtxt, source)
    d = "" if dt is None else dt.isoformat()
    wraw = (
        payload.get("scale_weight_lbs")
        if payload.get("scale_weight_lbs") is not None
        else payload.get("planned_weight_lbs")
        if payload.get("planned_weight_lbs") is not None
        else payload.get("billed_weight_lbs")
        if payload.get("billed_weight_lbs") is not None
        else payload.get("weight_tons_text")
    )
    w = parse_weight(wraw, source)
    wb = "" if w is None else str(int(round(w / 500.0)))
    return f"{site}|{driver}|{ticket}|{d}|{wb}"


def ingest_batch(
    conn: sqlite3.Connection,
    source: str,
    df: pd.DataFrame,
    batch_id: str,
    week: int,
    cfg: Messiness,
) -> IngestResult:
    res = IngestResult(source=source)
    if df is None or df.empty:
        return res
    now = datetime.now(timezone.utc).isoformat()

    id_field = {
        "ShipperFeed": "shipper_load_no",
        "CarrierExport": "carrier_ref",
        "DriverSubmission": "submission_id",
        "SystemOfRecord": "sor_id",
        "OpsSheet": "row_no",
    }[source]

    existing_ids = {
        r[0] for r in conn.execute("SELECT source_id FROM raw_rows WHERE source=?", (source,))
    }
    existing_hashes = {
        r[0] for r in conn.execute("SELECT content_hash FROM raw_rows WHERE source=?", (source,))
    }
    existing_dupkeys = {
        r[0] for r in conn.execute("SELECT dup_key FROM raw_rows WHERE source=?", (source,))
    }

    rows = []
    for payload in df.to_dict("records"):
        sid = str(payload[id_field])
        if sid in existing_ids:
            res.skipped_same_id += 1
            continue
        ch = content_fingerprint(source, payload)
        if ch in existing_hashes:
            res.skipped_same_content += 1
            continue
        dk = dup_key(source, payload)
        if dk in existing_dupkeys and dk.strip("|"):
            # New id, different content, but the same business tuple already
            # exists for this source. It is probably a perturbed re-export. We do
            # not link it and we do not silently absorb it -- we flag it.
            res.near_dup_flagged += 1
            res.near_dup_rows.append(payload)
            continue
        existing_ids.add(sid)
        existing_hashes.add(ch)
        existing_dupkeys.add(dk)
        rows.append((source, sid, batch_id, week, now, ch, dk, json.dumps(payload, default=str)))

    if rows:
        conn.executemany(
            "INSERT OR IGNORE INTO raw_rows"
            " (source, source_id, batch_id, week, ingested_at, content_hash, dup_key, payload_json)"
            " VALUES (?,?,?,?,?,?,?,?)",
            rows,
        )
        res.accepted = len(rows)
    return res
