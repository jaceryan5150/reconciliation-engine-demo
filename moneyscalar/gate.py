"""PART 2e -- the hard completeness gate.

AND, not weighted. No score. No "nine of ten is close enough." One failed check
is a HELD load. This is the line that makes a false promote *structurally*
prevented rather than *statistically unlikely* -- and the only reason verification can
assert false_promotes == 0 as a hard equality instead of a threshold, though only
as far as linkage is complete (see the CONDITIONAL note below).

`photo_verified` is the strictest check on purpose: a perfectly-agreeing load
with no bill of lading is still held. Softening that is precisely the failure
this whole artifact exists to refuse.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone

from moneyscalar.config import AUTO_THRESHOLD, Messiness
from moneyscalar.detectors import LoadView

GATE_REQUIREMENTS = (
    "identity_confident",
    "site_agreed",
    "weight_within_tol",
    "weight_evidence_present",
    "rate_within_tol",
    "date_within_tol",
    "photo_verified",
    "no_ambiguous_driver",
    "no_bad_row",
    "present_in_sor",
)

# A check can only PASS on evidence it actually saw.
#
# Measured 2026-07-26: every false promote at n>=2500 had the identical shape --
# blocking flag WEIGHT_OUT_OF_TOL, 4 of 5 source rows linked, and the missing one
# was always CarrierExport, which carries `scale_weight_lbs`. The row holding the
# planted defect never linked, the surviving sources agreed with each other, and
# the gate correctly found no disagreement in the view it was handed.
#
# The gate was not wrong. Its guarantee was silently CONDITIONAL on linkage being
# complete, and nothing enforced that precondition. Four witnesses agreeing is not
# agreement when there were five.
#
# So: absence of a source is not absence of a defect. A check whose required
# evidence is missing is UNVERIFIABLE, and unverifiable must be a distinct state
# from verified-clean -- it holds. This is the same discipline as keeping "could
# not observe" distinct from "confirmed absent".
REQUIRED_EVIDENCE: dict[str, tuple[str, ...]] = {
    # scale_weight_lbs is the physical measurement; planned/billed/ops-text are
    # derived or clerical and can agree with each other while the scale dissents.
    "weight_evidence_present": ("CarrierExport",),
}

_DETECTOR_FOR = {
    "site_agreed": "SITE_MISMATCH",
    "weight_within_tol": "WEIGHT_DRIFT",
    "rate_within_tol": "RATE_DRIFT",
    "date_within_tol": "DELIVERED_DATE_DRIFT",
    "photo_verified": "MISSING_PHOTO",
    "no_ambiguous_driver": "AMBIGUOUS_DRIVER",
    "no_bad_row": "BAD_ROW",
}


@dataclass(frozen=True)
class GateResult:
    load_key: str
    passed: bool
    checks: dict[str, bool] = field(default_factory=dict)
    blocking: list[str] = field(default_factory=list)


def evaluate(conn: sqlite3.Connection, view: LoadView, cfg: Messiness) -> GateResult:
    open_detectors = {
        r[0]
        for r in conn.execute(
            "SELECT detector FROM discrepancies WHERE load_key=? AND status='OPEN' AND blocks_gate=1",
            (view.load_key,),
        )
    }
    r = view.resolved
    checks: dict[str, bool] = {}
    checks["identity_confident"] = bool(
        not r.get("ambiguous") and float(r.get("confidence", 0.0)) >= AUTO_THRESHOLD
    )
    for req, det in _DETECTOR_FOR.items():
        checks[req] = det not in open_detectors
    checks["present_in_sor"] = bool(view.rows.get("SystemOfRecord"))
    for req, sources in REQUIRED_EVIDENCE.items():
        checks[req] = all(view.rows.get(s) for s in sources)

    blocking = [k for k in GATE_REQUIREMENTS if not checks[k]]
    return GateResult(view.load_key, not blocking, checks, blocking)


def promote(conn: sqlite3.Connection, gr: GateResult, week: int) -> bool:
    """passed -> PROMOTED. else -> HELD + exactly one human_touches row.

    One touch per load per week, maximum. A human looks at a load once and
    resolves everything on it. Counting per-discrepancy would inflate the naive
    baseline in our own favour, which would be a lie.
    """
    now = datetime.now(timezone.utc).isoformat()
    if gr.passed:
        conn.execute(
            "UPDATE loads SET status='PROMOTED', last_touched=? WHERE load_key=?", (now, gr.load_key)
        )
        return True
    conn.execute("UPDATE loads SET status='HELD', last_touched=? WHERE load_key=?", (now, gr.load_key))
    conn.execute(
        "INSERT OR IGNORE INTO human_touches (load_key, week, reason) VALUES (?,?,?)",
        (gr.load_key, week, ",".join(gr.blocking)),
    )
    return False
