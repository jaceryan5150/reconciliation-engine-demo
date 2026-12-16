"""PART 2b -- the identity ladder. Deterministic. Rule-weighted. No ML.

`AMBIGUOUS` is a first-class, respected outcome. The margin check runs BEFORE
the threshold check, so a 0.99 candidate with a 0.96 rival is AMBIGUOUS, not a
match. That inversion is the whole hold-don't-guess doctrine, in three lines.

This module must never import `truth`. A test enforces it by AST scan.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime

from rapidfuzz import fuzz

from moneyscalar import aliases
from moneyscalar.config import (
    AMBIG_MARGIN,
    AUTO_THRESHOLD,
    FUZZY_WEIGHTS,
    HOLD_FLOOR,
    SITE_FUZZY_AUTO,
    SITE_FUZZY_FLOOR,
    SITE_FUZZY_MARGIN,
    SITE_SOURCES,
    WEIGHT_PROX_SCALE,
    Messiness,
)
from moneyscalar.normalize import driver_key, norm_site


@dataclass(frozen=True)
class Cand:
    key: str
    score: float
    parts: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class Resolution:
    load_key: str | None
    method: str
    confidence: float
    rivals: list[tuple[str, float]] = field(default_factory=list)
    rule_chain: list[str] = field(default_factory=list)


@dataclass
class SiteResolution:
    site_id: str | None
    method: str          # SEED | ALIAS | FUZZY_AUTO | UNRESOLVED
    ratio: float         # best string similarity (1.0 when registry-resolved)
    rivals: list[tuple[str, float]] = field(default_factory=list)

    @property
    def verified(self) -> bool:
        return self.site_id is not None


@dataclass
class DriverResolution:
    driver_id: str | None
    method: str          # SEED | ALIAS | AMBIGUOUS | UNRESOLVED
    candidates: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# entity resolution
# --------------------------------------------------------------------------- #
class EntityResolver:
    """Caches surface -> entity resolution for a week. Registry first, fuzzy last."""

    def __init__(self, conn: sqlite3.Connection, site_canon: dict[str, str]):
        self.conn = conn
        # site_id -> normalized canonical name (the master list; not the truth object)
        self.site_canon = {sid: norm_site(nm) for sid, nm in site_canon.items()}
        self._site_cache: dict[tuple[str, str], SiteResolution] = {}
        self._driver_cache: dict[tuple[str, str], DriverResolution] = {}

    def invalidate(self) -> None:
        self._site_cache.clear()
        self._driver_cache.clear()

    def site(self, surface_raw: str | None, source: str) -> SiteResolution:
        surf = norm_site(surface_raw)
        ck = (surf, source)
        hit = self._site_cache.get(ck)
        if hit is not None:
            return hit
        res = self._resolve_site(surf, source)
        self._site_cache[ck] = res
        return res

    def _resolve_site(self, surf: str, source: str) -> SiteResolution:
        if not surf:
            return SiteResolution(None, "UNRESOLVED", 0.0)
        ids = aliases.lookup(self.conn, "site", surf, source)
        if len(ids) == 1:
            aliases.bump(self.conn, "site", surf)
            return SiteResolution(ids[0], "ALIAS", 1.0)
        if len(ids) > 1:
            return SiteResolution(None, "UNRESOLVED", 0.0, [(i, 1.0) for i in ids])

        scored = sorted(
            ((sid, fuzz.token_sort_ratio(surf, canon) / 100.0) for sid, canon in self.site_canon.items()),
            key=lambda x: -x[1],
        )
        best = scored[0]
        second = scored[1] if len(scored) > 1 else ("", 0.0)
        if best[1] >= SITE_FUZZY_AUTO and (best[1] - second[1]) >= SITE_FUZZY_MARGIN:
            return SiteResolution(best[0], "FUZZY_AUTO", best[1])
        if best[1] < SITE_FUZZY_FLOOR:
            return SiteResolution(None, "UNRESOLVED", best[1])
        return SiteResolution(None, "UNRESOLVED", best[1], [best, second])

    def driver(self, surface_raw: str | None, source: str) -> DriverResolution:
        surf = driver_key(surface_raw)
        ck = (surf, source)
        hit = self._driver_cache.get(ck)
        if hit is not None:
            return hit
        ids = aliases.lookup(self.conn, "driver", surf, source)
        if len(ids) == 1:
            res = DriverResolution(ids[0], "ALIAS", ids)
        elif len(ids) > 1:
            res = DriverResolution(None, "AMBIGUOUS", ids)
        else:
            res = DriverResolution(None, "UNRESOLVED", [])
        self._driver_cache[ck] = res
        return res


# --------------------------------------------------------------------------- #
# the HOLD rule -- isolated on purpose, tested in isolation
# --------------------------------------------------------------------------- #
MIN_COMPONENTS = 2
# Margin required to link when NO entity (site/driver) agreed -- i.e. when the
# only evidence is a measurement. Three times the normal margin: measurements
# alone must be overwhelming or they must hold.
NO_ENTITY_MARGIN = 0.18
# How many plausible homes an unplaced row may taint. Bounded so one bad row
# cannot hold the whole week.
MAX_TAINT = 4
_EMPTY: frozenset[str] = frozenset()


def decide(best: Cand | None, second: Cand | None, chain: list[str]) -> Resolution:
    if best is None:
        return Resolution(None, "NEW", 0.0, [], chain + ["no candidates -> NEW"])
    if best.parts and len(best.parts) < MIN_COMPONENTS:
        # One agreeing field is not an identity. "Same day" is not "same load".
        return Resolution(
            None, "NEW", 0.0, [],
            chain + [f"only {len(best.parts)} comparable field(s) -> insufficient evidence -> NEW"],
        )

    # No ENTITY agreed -- we matched on measurements alone (a weight and a
    # timestamp). Two loads of similar weight on the same day are not the same
    # load, and a matcher that thinks they are will weld them together. Demand a
    # decisive margin, or hold. Holding costs a touch; welding costs the truth.
    entity_backed = any(best.parts.get(f, 0.0) > SILENT for f in ("site", "driver"))
    margin = (best.score - second.score) if second is not None else 1.0
    if not entity_backed and margin < NO_ENTITY_MARGIN:
        return Resolution(
            None, "AMBIGUOUS", best.score,
            [(best.key, best.score)] + ([(second.key, second.score)] if second else []),
            chain + [
                f"no site or driver agreed (matched on {sorted(best.parts)} only) and margin "
                f"{margin:.3f} < {NO_ENTITY_MARGIN} -> a weight and a date are not an identity -> HOLD"
            ],
        )

    if second is not None and (best.score - second.score) < AMBIG_MARGIN:
        return Resolution(
            None,
            "AMBIGUOUS",
            best.score,
            [(best.key, best.score), (second.key, second.score)],
            chain + [
                f"margin {best.score - second.score:.3f} < {AMBIG_MARGIN} "
                f"({best.key}={best.score:.3f} vs {second.key}={second.score:.3f}) -> AMBIGUOUS"
            ],
        )
    if best.score >= AUTO_THRESHOLD:
        return Resolution(best.key, "FUZZY", best.score, [], chain + [f"score {best.score:.3f} >= {AUTO_THRESHOLD} -> LINK"])
    if best.score >= HOLD_FLOOR:
        return Resolution(
            None,
            "AMBIGUOUS",
            best.score,
            [(best.key, best.score)],
            chain + [f"score {best.score:.3f} in [{HOLD_FLOOR}, {AUTO_THRESHOLD}) -> HOLD"],
        )
    return Resolution(None, "NEW", 0.0, [], chain + [f"score {best.score:.3f} < {HOLD_FLOOR} -> NEW load"])


# --------------------------------------------------------------------------- #
# scoring
# --------------------------------------------------------------------------- #
def _date_prox(
    a: datetime | None,
    load: dict | datetime | None,
    window_h: float,
    date_only_cmp: bool,
) -> float | None:
    """Proximity of an instant to a load's delivery WINDOW, not to one timestamp.

    A load does not have "a" time. It has a billing stamp that lags by hours, a
    driver stamp on a truck-cab clock that is skewed by hours, and a shipper
    stamp that is the actual instant. Picking one of them as "the" time and
    scoring everything against it means the CORRECT load only scores ~0.89 on
    date -- which leaves exactly enough room for a near-twin at the same site to
    come within the ambiguity margin and force a hold. The load's time is an
    interval spanned by what its sources say. Score against the interval.
    """
    if a is None or load is None:
        return None
    if isinstance(load, datetime):
        lo = hi = load
    else:
        lo, hi = load.get("dt_min"), load.get("dt_max")
        if lo is None or hi is None:
            return None
    if a < lo:
        gap = (lo - a).total_seconds() / 3600.0
    elif a > hi:
        gap = (a - hi).total_seconds() / 3600.0
    else:
        gap = 0.0
    if date_only_cmp:
        # the source lost the hour; comparing instants would fire on everything
        gap = max(0.0, gap - 24.0)
    return max(0.0, 1.0 - gap / window_h)


SILENT = 0.5  # a candidate that has not answered this question at all


def comparable_fields(row: dict, cands: list[dict], site_res: SiteResolution, drv_res: DriverResolution) -> list[str]:
    """The fields this row can be scored on, FIXED across the whole candidate set.

    This fixed denominator is the point. Renormalizing per-candidate over only
    the fields a given pair happens to share systematically REWARDS candidates
    that have less evidence: a load that has never said which site it is at gets
    scored on its two best fields and out-ranks the load that actually matches on
    site. That single mistake was worth ~38% of ShipperFeed rows going ambiguous
    at 10x volume -- an epsilon that RISES with volume, which is the thesis
    inverted. Silence must be neutral, not free.
    """
    out: list[str] = []
    if site_res.verified and any(c.get("site_id") for c in cands):
        out.append("site")
    if drv_res.driver_id and any(c.get("driver_id") for c in cands):
        out.append("driver")
    if row.get("_dt") is not None:
        out.append("date")
    if row.get("_weight") is not None:
        out.append("weight")
    if row.get("_customer") and any(c.get("customer_id") for c in cands):
        out.append("customer")
    return out


def score_candidate(
    row: dict,
    load: dict,
    site_res: SiteResolution,
    drv_res: DriverResolution,
    cfg: Messiness,
    date_only_cmp: bool,
    fields: list[str],
) -> Cand:
    """Score against a FIXED field set. Matched > silent > contradicted."""
    parts: dict[str, float] = {}

    for f in fields:
        if f == "site":
            # A registry-verified surface is hard evidence (1.0 / 0.0). A load
            # that has no site yet is SILENT -- neutral, neither vouched for nor
            # ruled out. An UNVERIFIED surface on the row itself never gets here:
            # `resolve` refuses to auto-link on it at all.
            parts["site"] = SILENT if not load.get("site_id") else (
                1.0 if site_res.site_id == load["site_id"] else 0.0
            )
        elif f == "driver":
            parts["driver"] = SILENT if not load.get("driver_id") else (
                1.0 if drv_res.driver_id == load["driver_id"] else 0.0
            )
        elif f == "date":
            dp = _date_prox(row["_dt"], load, cfg.match_time_window_hours, date_only_cmp)
            parts["date"] = SILENT if dp is None else dp
        elif f == "weight":
            lw = load.get("weight")
            parts["weight"] = SILENT if lw is None else max(
                0.0, 1.0 - abs(row["_weight"] - lw) / (WEIGHT_PROX_SCALE * cfg.weight_tolerance_lbs)
            )
        elif f == "customer":
            lc = load.get("customer_id")
            parts["customer"] = SILENT if not lc else (1.0 if row["_customer"] == lc else 0.0)

    denom = sum(FUZZY_WEIGHTS[k] for k in fields) or 1.0
    score = sum(FUZZY_WEIGHTS[k] * v for k, v in parts.items()) / denom
    return Cand(load["load_key"], score, parts)


def site_res_surface(row: dict) -> str:
    return row.get("_site_norm", "")


# --------------------------------------------------------------------------- #
# the ladder
# --------------------------------------------------------------------------- #
class LoadIndex:
    """In-memory index of this week's loads. Blocking keeps the ladder O(1)-ish."""

    def __init__(self) -> None:
        self.loads: dict[str, dict] = {}
        self.by_ticket: dict[str, set[str]] = {}      # exact normalized ticket
        self.by_ticket_ocr: dict[str, set[str]] = {}  # OCR-class-invariant ticket
        self.by_site_day: dict[tuple[str, int], set[str]] = {}
        self.by_drv_day: dict[tuple[str, int], set[str]] = {}
        self.by_wt_day: dict[tuple[int, int], set[str]] = {}
        self.by_nosite_day: dict[int, set[str]] = {}
        self.by_day: dict[int, set[str]] = {}
        self.sources_on: dict[str, set[str]] = {}

    @staticmethod
    def _day(dt: datetime | None) -> int:
        return -1 if dt is None else int(dt.timestamp() // 86400)

    WBUCKET = 250.0
    WSPAN = 2
    MAX_CANDS = 320

    @classmethod
    def _wb(cls, w: float | None) -> int | None:
        return None if w is None else int(w // cls.WBUCKET)

    def add(self, load: dict) -> None:
        k = load["load_key"]
        self.loads[k] = load
        self.sources_on.setdefault(k, set())
        self.reindex(load)

    def mark_source(self, load_key: str, source: str) -> None:
        self.sources_on.setdefault(load_key, set()).add(source)

    def reindex(self, load: dict) -> None:
        k = load["load_key"]
        if load.get("site_id"):
            for bucket in self.by_nosite_day.values():
                bucket.discard(k)   # it has told us where it is; it is no longer unknown
        if load.get("ticket_norm"):
            self.by_ticket.setdefault(load["ticket_norm"], set()).add(k)
            self.by_ticket_ocr.setdefault(load["ticket_ocr"], set()).add(k)
        d = self._day(load.get("dt"))
        wb = self._wb(load.get("weight"))
        for dd in (d - 1, d, d + 1):
            self.by_day.setdefault(dd, set()).add(k)
            if load.get("site_id"):
                self.by_site_day.setdefault((load["site_id"], dd), set()).add(k)
            else:
                self.by_nosite_day.setdefault(dd, set()).add(k)
            if load.get("driver_id"):
                self.by_drv_day.setdefault((load["driver_id"], dd), set()).add(k)
            if wb is not None:
                self.by_wt_day.setdefault((wb, dd), set()).add(k)

    def candidates(
        self,
        site_id: str | None,
        dt: datetime | None,
        weight: float | None = None,
        driver_id: str | None = None,
    ) -> list[dict]:
        """Blocking: the UNION of every key we have, never a fall-through chain.

        A fall-through ("block by site; only if that's empty, try weight") is a
        trap. A load whose site is not yet known is *invisible* to a site block,
        so the site block returns the wrong neighbours, scores them, and either
        invents a phantom load or welds the row onto someone else's. The union
        costs candidates; the fall-through costs correctness.

        Weight is a *supporting* key, never the sole one for a source whose
        weight is the thing under dispute -- otherwise a 6,000 lb discrepancy
        blocks itself out of its own load and the gate never sees it.
        """
        d = self._day(dt)
        days = (d - 1, d, d + 1)
        keys: set[str] = set()
        if site_id:
            for dd in days:
                keys |= self.by_site_day.get((site_id, dd), _EMPTY)
        if driver_id:
            for dd in days:
                keys |= self.by_drv_day.get((driver_id, dd), _EMPTY)
        elif site_id:
            # A row with a site but NO driver (ShipperFeed) must also consider
            # every load that has not yet said where it is -- silence is not a
            # mismatch. We do this ONLY here: a row that HAS a driver already has
            # a strong key and does not need the unknown bucket, and pulling the
            # unknown bucket into every source's block would drag in nearly every
            # load in the week (loads are born from a billing row, which carries
            # no site at all) and collapse every margin.
            for dd in days:
                keys |= self.by_nosite_day.get(dd, _EMPTY)
        # Weight is a blocking key of LAST resort. It is O(volume) wide -- at 10x
        # it drags 200 candidates into every comparison and the margins collapse --
        # and for CarrierExport it is the disputed quantity itself.
        if not keys:
            wb = self._wb(weight)
            if wb is not None:
                for dd in days:
                    for b in range(wb - self.WSPAN, wb + self.WSPAN + 1):
                        keys |= self.by_wt_day.get((b, dd), _EMPTY)
        if not keys:
            for dd in days:
                keys |= set(list(self.by_day.get(dd, _EMPTY))[: self.MAX_CANDS])
        return [self.loads[k] for k in keys]


def resolve(
    idx: LoadIndex,
    source: str,
    row: dict,
    site_res: SiteResolution,
    drv_res: DriverResolution,
    cfg: Messiness,
) -> Resolution:
    """The rung ladder. Returns a Resolution; AMBIGUOUS is a legitimate answer."""
    chain: list[str] = [f"source={source}"]
    tnorm, tocr = row.get("_ticket_norm", ""), row.get("_ticket_ocr", "")

    # rung 1: exact ticket
    if tnorm:
        hits = sorted(idx.by_ticket.get(tnorm, _EMPTY))
        if len(hits) == 1:
            return Resolution(hits[0], "TICKET_EXACT", 1.00, [], chain + [f"TICKET_EXACT {tnorm}"])
        if len(hits) > 1:
            return Resolution(
                None, "AMBIGUOUS", 1.00, [(h, 1.0) for h in hits[:2]],
                chain + [f"ticket {tnorm} hits {len(hits)} loads -> AMBIGUOUS"],
            )

        # rung 2: OCR-invariant ticket
        hits = sorted(idx.by_ticket_ocr.get(tocr, _EMPTY))
        if len(hits) == 1:
            return Resolution(hits[0], "TICKET_OCR", 0.97, [], chain + [f"TICKET_OCR {tnorm}~{tocr}"])
        if len(hits) > 1:
            return Resolution(
                None, "AMBIGUOUS", 0.97, [(h, 0.97) for h in hits[:2]],
                chain + [f"OCR class {tocr} hits {len(hits)} loads -> AMBIGUOUS. Refusing to pick."],
            )

        # rung 3: a ticket is a HARD identifier. If this row carries one and no
        # load holds it, this row IS a new load. Falling through to fuzzy here is
        # how a ticketed row gets welded onto somebody else's load.
        return Resolution(
            None, "NEW", 0.0, [],
            chain + [f"ticket {tnorm} matches no existing load -> NEW load (a ticket is a hard key)"],
        )

    date_only_cmp = source == "OpsSheet"
    cands = idx.candidates(
        site_res.site_id, row.get("_dt"), row.get("_weight"), drv_res.driver_id
    )

    # A source reports a given load AT MOST ONCE. A load that already carries a
    # row from this source is not a candidate for another one -- a second
    # CarrierExport row is either a duplicate (caught at ingest) or a different
    # load, never more evidence about the same one. Without this, a row whose own
    # load is missing from the block cheerfully welds itself onto the neighbour,
    # and two real loads become one -- which is a worse failure than a false
    # promote, because after it there is no longer a load to be right about.
    taken = idx.sources_on
    cands = [c for c in cands if source not in taken.get(c["load_key"], ())]

    if not cands:
        return decide(None, None, chain + ["no blocked candidates"])

    # rung 4: ALIAS -- both entities resolved through the registry, matched on
    # (site_id, driver_id, date +/- tolerance). Weight is NOT consulted: the
    # weight is what we are here to *check*, so using it as an identity key
    # would be circular and would hide exactly the disputes we exist to catch.
    # An UNKNOWN value is not a MISMATCH. A load assembled from a SystemOfRecord
    # row alone has no driver yet -- that is silence, not denial. A keyed rung
    # that treats silence as "not this one" will declare a unique match against
    # some *other* load and weld two real loads together. So a key is only
    # discriminating when every candidate has actually answered the question.
    def _in_window(c: dict) -> bool:
        return (_date_prox(row["_dt"], c, cfg.time_tolerance_hours, date_only_cmp) or 0.0) > 0.0

    def _keyed(field: str, value: str) -> tuple[list[dict], bool]:
        """-> (candidates matching the key, whether any candidate is SILENT on it)."""
        window = [c for c in cands if _in_window(c)]
        silent = any(not c.get(field) for c in window)
        return [c for c in window if c.get(field) == value], silent

    if row.get("_dt") is not None and site_res.verified and drv_res.driver_id:
        hits, silent = _keyed("driver_id", drv_res.driver_id)
        hits = [c for c in hits if c.get("site_id") == site_res.site_id]
        if len(hits) == 1 and not silent:
            return Resolution(
                hits[0]["load_key"], "ALIAS", 0.93, [],
                chain + [
                    f"ALIAS key (site={site_res.site_id}, driver={drv_res.driver_id},"
                    f" dt+/-{cfg.time_tolerance_hours}h) -> unique"
                ],
            )

    # rung 4b: KEYED-by-driver. The driver and the delivery window agree and no
    # other load in the window shares that driver -- and every load in the window
    # has told us who its driver is. Weight is deliberately NOT consulted: the
    # whole reason this row exists is to tell us what the scale said, and letting
    # a disagreeing weight veto the identity is how the disagreement escapes the
    # load it belongs to and the load then bills clean.
    if row.get("_dt") is not None and drv_res.driver_id:
        hits, silent = _keyed("driver_id", drv_res.driver_id)
        hits = [
            c for c in hits
            if not (site_res.verified and c.get("site_id") and c["site_id"] != site_res.site_id)
        ]
        if len(hits) == 1 and not silent:
            return Resolution(
                hits[0]["load_key"], "ALIAS", 0.93, [],
                chain + [
                    f"KEYED (driver={drv_res.driver_id}, dt+/-{cfg.time_tolerance_hours}h) -> unique,"
                    f" and no candidate is silent on its driver; weight NOT used as an identity key"
                ],
            )
        if silent:
            chain.append("a candidate has no driver recorded -- silence is not a mismatch -> FUZZY")

    # rung 5: fuzzy composite
    fields = comparable_fields(row, cands, site_res, drv_res)
    scored = sorted(
        (score_candidate(row, c, site_res, drv_res, cfg, date_only_cmp, fields) for c in cands),
        key=lambda c: -c.score,
    )
    best = scored[0] if scored else None
    second = scored[1] if len(scored) > 1 else None
    if best is not None:
        chain.append(
            f"FUZZY best={best.key} {best.score:.3f} "
            f"parts={ {k: round(v, 2) for k, v in best.parts.items()} }"
        )
    res = decide(best, second, chain)

    # If we are going to HOLD, report EVERY load this row might plausibly belong
    # to, not just the best one. The pipeline taints all of them, and a tainted
    # load cannot promote. This is the rule that closes the worst hole in the
    # design: a CarrierExport row carrying a 6,000 lb dispute scores *badly*
    # against its own load precisely BECAUSE the weight disagrees -- so it can
    # rank second, get held against some other load, and leave the real load
    # looking pristine. It then promotes. The disagreement was real, the source
    # was there, and the engine billed it anyway. Never place a hold on one load
    # when the row might belong to another; hold them all until the row is placed.
    if res.method in ("AMBIGUOUS", "UNVERIFIED_SURFACE"):
        plausible = [(c.key, c.score) for c in scored if c.score >= HOLD_FLOOR][:MAX_TAINT]
        if plausible:
            res = Resolution(None, res.method, res.confidence, plausible, res.rule_chain)

    # The unverified-surface rule. A site-bearing source whose spelling the
    # registry has never seen may not auto-link, no matter how well the other
    # fields agree. It HOLDS -- and the touch that costs is the touch that
    # teaches. Once the spelling is registered, this branch is never taken for
    # it again, at any volume, forever.
    site_unverified = (
        source in SITE_SOURCES and bool(row.get("_site_norm")) and not site_res.verified
    )
    if site_unverified and res.method == "FUZZY" and best is not None:
        # UNVERIFIED_SURFACE is a DIFFERENT hold from AMBIGUOUS, and the
        # distinction is load-bearing. Here, every field except the spelling
        # says this row belongs to exactly one load, uniquely and by a clear
        # margin -- we hold only because we have never seen the spelling. That
        # is a hold a reviewer can safely resolve, and learning from it is sound.
        # An AMBIGUOUS hold means two loads are genuinely indistinguishable, and
        # learning from THAT is how a guess gets written into the registry and
        # repeated forever. Same hold, opposite epistemics.
        return Resolution(
            None,
            "UNVERIFIED_SURFACE",
            best.score,
            [(best.key, best.score)],
            res.rule_chain
            + [
                f"site surface '{row['_site_norm']}' is NOT in the registry "
                f"(closest {site_res.rivals or 'none'} @ {site_res.ratio:.2f}); "
                f"every other field uniquely identifies {best.key} @ {best.score:.3f} "
                f"-> HOLD for a spelling, do not guess"
            ],
        )
    return res
