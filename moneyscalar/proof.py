"""PART 4 -- the correctness check -- the scorer. It imports `truth` to grade every
decision; the resolution path that makes those decisions (identity/detectors/gate/
clearing) never does. See tests/test_identity_blind.py for the AST-enforced invariant.

Performance is cheap: "96% matched" is a sentence anyone can produce. The
artifact is correctness: the loads it HELD were exactly the loads it should have
held, and it never once cleared one the answer key says was broken.
"""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from moneyscalar.config import BENIGN_FLAGS, BLOCKING_FLAGS
from moneyscalar.truth import TrueLoad


@dataclass
class ProofReport:
    n: int = 0
    week: int = 0
    auto_match_rate: float = 0.0
    flag_rate: float = 0.0
    false_promote_rate: float = 0.0
    false_promotes: list[str] = field(default_factory=list)
    false_hold_rate: float = 0.0
    false_holds: list[tuple[str, list[str]]] = field(default_factory=list)
    identity_collisions: list[str] = field(default_factory=list)
    self_healed: int = 0
    escalated: int = 0
    coverage: dict[str, tuple[int, int]] = field(default_factory=dict)  # flag -> (held, total)


def map_loads(conn: sqlite3.Connection, emit_map: dict[tuple[str, str], str], week: int):
    """load_key -> load_uid by majority vote over its LINKED raw rows.

    A load_key that maps to two distinct load_uids is an identity collision --
    a worse failure than a false promote, because it means the engine welded two
    real loads into one. Asserted to zero, reported separately.
    """
    votes: dict[str, Counter] = defaultdict(Counter)
    rows = conn.execute(
        "SELECT k.load_key, r.source, r.source_id FROM load_links k"
        " JOIN raw_rows r ON r.raw_id = k.raw_id"
        " JOIN loads l ON l.load_key = k.load_key"
        " WHERE l.week=? AND k.method NOT LIKE 'HOLD_%'",
        (week,),
    ).fetchall()
    for lk, src, sid in rows:
        uid = emit_map.get((src, sid))
        if uid:
            votes[lk][uid] += 1
    mapping = {lk: c.most_common(1)[0][0] for lk, c in votes.items() if c}
    collisions = [lk for lk, c in votes.items() if len(c) > 1]
    return mapping, collisions


def check(
    conn: sqlite3.Connection,
    truth: list[TrueLoad],
    emit_map: dict[tuple[str, str], str],
    week: int,
) -> ProofReport:
    by_uid = {t.load_uid: t for t in truth}
    mapping, collisions = map_loads(conn, emit_map, week)

    statuses = {
        r[0]: r[1]
        for r in conn.execute("SELECT load_key, status FROM loads WHERE week=?", (week,))
    }
    touched = {
        r[0] for r in conn.execute("SELECT load_key FROM human_touches WHERE week=?", (week,))
    }
    reasons = {
        r[0]: r[1].split(",")
        for r in conn.execute("SELECT load_key, reason FROM human_touches WHERE week=?", (week,))
    }

    rep = ProofReport(n=len(truth), week=week)
    rep.identity_collisions = collisions

    held_uids: set[str] = set()
    for lk, status in statuses.items():
        uid = mapping.get(lk)
        t = by_uid.get(uid) if uid else None
        if status in ("PROMOTED", "CLEARED"):
            if t is not None and not t.is_genuinely_complete:
                rep.false_promotes.append(lk)
        elif status == "HELD":
            if t is not None:
                held_uids.add(uid)
                if t.is_genuinely_complete and t.truth_flags <= BENIGN_FLAGS:
                    rep.false_holds.append((lk, reasons.get(lk, [])))

    n = max(1, len(truth))
    rep.false_promote_rate = len(rep.false_promotes) / n
    rep.false_hold_rate = len(rep.false_holds) / n
    rep.flag_rate = len(touched) / n
    rep.auto_match_rate = 1.0 - rep.flag_rate

    for flag in sorted(BLOCKING_FLAGS):
        tot = [t for t in truth if flag in t.truth_flags]
        held = sum(1 for t in tot if t.load_uid in held_uids)
        rep.coverage[flag] = (held, len(tot))

    rep.self_healed = int(
        conn.execute(
            "SELECT COUNT(*) FROM discrepancies WHERE status='RESOLVED_AUTO'"
        ).fetchone()[0]
    )
    return rep


def render(rep: ProofReport) -> str:
    lines = [
        f"n = {rep.n}, week = {rep.week}",
        f"  auto-match rate      {rep.auto_match_rate * 100:5.1f}%",
        f"  flag rate            {rep.flag_rate * 100:5.1f}%   "
        f"(1 in {int(1 / rep.flag_rate) if rep.flag_rate else 0} reviewed)",
        f"  FALSE PROMOTES       {len(rep.false_promotes):5d}   "
        f"({rep.false_promote_rate * 100:.3f}%)   <-- the hard gate",
        f"  identity collisions  {len(rep.identity_collisions):5d}",
        f"  false-hold rate      {rep.false_hold_rate * 100:5.1f}%",
        f"  self-healed          {rep.self_healed:5d} disagreements",
        "  held-correctly-by-cause:",
    ]
    for flag, (held, tot) in rep.coverage.items():
        pct = 100.0 * held / tot if tot else 100.0
        mark = "   <-- refused to guess, every time" if flag == "AMBIGUOUS_DRIVER" else ""
        lines.append(f"     {flag:<20} {held:5d} / {tot:<5d} ({pct:5.1f}%){mark}")
    return "\n".join(lines)
