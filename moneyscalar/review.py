"""Simulated human reviewer. Produces the learn-back.

This module is NOT allowed to read `truth`. It sees exactly what a reviewer
sees: the source rows on the held load, the blocking reasons, and the site
master. If it could peek at the answer key, the epsilon curve would be a
measure of the answer key, not of the mechanism. A test enforces the import ban.

The honest floor lives here. A reviewer can teach the system a spelling. A
reviewer cannot conjure a bill of lading that does not exist, cannot settle a
real weight dispute from their desk, and must not pick between two drivers whose
names are genuinely identical in the text. Those touches are irreducible -- and
they are why epsilon plateaus above zero instead of going to zero.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from rapidfuzz import fuzz

from moneyscalar import aliases
from moneyscalar.config import (
    ALIAS_CORROBORATION,
    HUMAN_ALIAS_MIN_MARGIN,
    HUMAN_ALIAS_MIN_RATIO,
    SITE_SOURCES,
    Messiness,
)
from moneyscalar.normalize import norm_site

# A reviewer may only register a spelling from a held row whose every OTHER field
# already puts it on this load, uniquely and by a clear margin. Below this, the
# row itself is in doubt and its spelling teaches nothing trustworthy.
TEACH_MIN_SCORE = 0.90

# Blocking reasons a human cannot make go away by learning something.
IRREDUCIBLE = frozenset(
    {"photo_verified", "no_ambiguous_driver", "weight_within_tol", "rate_within_tol", "no_bad_row"}
)


@dataclass(frozen=True)
class HumanDecision:
    load_key: str
    action: str  # RESOLVE_ALIAS | CONFIRM_HOLD | ESCALATE
    aliases_taught: list[tuple[str, str, str, str | None]] = field(default_factory=list)
    note: str = ""


def _site_evidence(conn: sqlite3.Connection, load_key: str):
    """-> (unregistered_surfaces, witnessed_site_id, load_is_hard_keyed).

    The witness is another source ON THIS LOAD whose site name the registry
    already knows. `hard_keyed` means this load was assembled on a ticket -- a
    hard identifier -- so the witness is vouching for a load whose identity was
    not itself a guess. We refuse to learn from a load whose own identity was
    inferred, because that is how one guess compounds into a registry entry and
    then into every future decision.
    """
    rows = conn.execute(
        "SELECT r.source, k.method, k.score, r.payload_json FROM load_links k"
        " JOIN raw_rows r ON r.raw_id=k.raw_id WHERE k.load_key=?",
        (load_key,),
    ).fetchall()
    unregistered: list[str] = []
    witness: str | None = None
    hard = False
    for source, method, score, payload_json in rows:
        if method in ("TICKET_EXACT", "TICKET_OCR"):
            hard = True
        if source not in SITE_SOURCES:
            continue
        surf = norm_site(json.loads(payload_json).get("site_text"))
        if not surf:
            continue
        ids = aliases.lookup(conn, "site", surf, source)
        if len(ids) == 1:
            witness = witness or ids[0]
            continue
        if ids:
            continue  # surface already maps to >1 site: genuinely ambiguous, not ours to fix
        # Only an UNVERIFIED_SURFACE hold is a candidate for learning, and only
        # when the row's OTHER fields put it on this load uniquely and strongly.
        # A HOLD_AMBIGUOUS row is attached to its best rival -- which may be the
        # wrong load -- and learning its spelling from that load is how a guess
        # becomes a permanent, confidently-wrong registry entry.
        if method == "HOLD_UNVERIFIED_SURFACE" and score >= TEACH_MIN_SCORE:
            unregistered.append(surf)
        elif method in ("TICKET_EXACT", "TICKET_OCR", "ALIAS", "NEW"):
            unregistered.append(surf)  # hard-keyed row: the ticket already vouched
    return sorted(set(unregistered)), witness, hard


def review_held(
    conn: sqlite3.Connection,
    week: int,
    cfg: Messiness,
    site_master: dict[str, str],
) -> list[HumanDecision]:
    canon = {sid: norm_site(nm) for sid, nm in site_master.items()}
    decisions: list[HumanDecision] = []

    held = conn.execute("SELECT load_key, reason FROM human_touches WHERE week=?", (week,)).fetchall()

    # Pass 1: collect every proposed surface -> site mapping across ALL held loads.
    proposals: dict[str, Counter] = defaultdict(Counter)
    for load_key, _reason in held:
        surfaces, witness, hard = _site_evidence(conn, load_key)
        if not (witness and hard):
            continue
        for surf in surfaces:
            proposals[surf][witness] += 1

    # Pass 2: register only the CORROBORATED, UNCONTESTED mappings. Two
    # independent loads must agree, and no load may propose a different site for
    # the same spelling. A single mis-attached row is then not enough to write a
    # wrong answer into the registry -- which matters, because a wrong alias is
    # not a one-off error, it is an error the mechanism repeats forever.
    confirmed: dict[str, str] = {}
    for surf, votes in proposals.items():
        if len(votes) > 1:
            continue  # loads disagree about what this spelling means: not ours to settle
        site_id, n = votes.most_common(1)[0]
        if n >= ALIAS_CORROBORATION:
            confirmed[surf] = site_id

    for load_key, reason in held:
        blocking = set(reason.split(","))

        # A reviewer opening a load for an irreducible reason (no BOL, real
        # weight dispute) has the load in front of them anyway. They will also
        # tell you what that site is called. The touch you cannot avoid should
        # still teach you something -- refusing to learn from it would be
        # throwing away information you already paid for.
        taught: list[tuple[str, str, str, str | None]] = []
        surfaces, witness, hard = _site_evidence(conn, load_key)
        for surf in surfaces:
            if surf in confirmed:
                # Corroborated by another source on this ticket-keyed load, and
                # agreed by at least one other load. The reviewer reads the rows
                # side by side and registers the mapping. No answer key required.
                taught.append(("site", surf, confirmed[surf], None))
                continue
            if witness and hard:
                continue  # proposed, but not yet corroborated. Wait for a second witness.
            # No corroborating source at all. A person now has only the string and
            # the site master. They register it ONLY when one site is an
            # overwhelming winner -- an obvious typo. They do NOT resolve
            # "Ridge 5" when there are four Ridges; they pick up the phone.
            scored = sorted(
                ((sid, fuzz.token_sort_ratio(surf, c) / 100.0) for sid, c in canon.items()),
                key=lambda x: -x[1],
            )
            best = scored[0]
            second = scored[1] if len(scored) > 1 else ("", 0.0)
            if best[1] >= HUMAN_ALIAS_MIN_RATIO and (best[1] - second[1]) >= HUMAN_ALIAS_MIN_MARGIN:
                taught.append(("site", surf, best[0], None))

        for kind, surface, entity, source in taught:
            aliases.learn(conn, kind, surface, entity, source, "HUMAN", week)

        if blocking & IRREDUCIBLE:
            # Nothing about the *blocking reason* is learnable. A person spends
            # the time and the mechanism is no smarter about that reason
            # afterwards. This is the floor, and it does not move.
            act = "CONFIRM_HOLD" if "photo_verified" in blocking else "ESCALATE"
            decisions.append(
                HumanDecision(load_key, act, taught, f"irreducible: {sorted(blocking & IRREDUCIBLE)}")
            )
        elif taught:
            decisions.append(
                HumanDecision(
                    load_key, "RESOLVE_ALIAS", taught, f"registered {len(taught)} surface form(s)"
                )
            )
        else:
            decisions.append(HumanDecision(load_key, "ESCALATE", [], f"blocking={sorted(blocking)}"))

    return decisions
