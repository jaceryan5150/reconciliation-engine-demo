"""PART 1a -- the planted ground truth.

Nothing downstream of this module is allowed to import it except `proof.py`.
`load_uid` is never emitted to any source: the engine has no shortcut.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from moneyscalar.config import BLOCKING_FLAGS, SITE_SOURCES, Messiness

_SITE_SRC = sorted(SITE_SOURCES)

EPOCH = datetime(2027, 1, 4, tzinfo=timezone.utc)  # a Monday, in the future, synthetic


@dataclass(frozen=True)
class TrueLoad:
    load_uid: str
    week: int
    site_id: str
    site_canonical: str
    driver_id: str
    driver_canonical: str
    truck_id: str
    customer_id: str
    true_weight_lbs: float
    true_rate_usd: float
    true_delivered_at: datetime
    true_ticket_no: str
    is_genuinely_complete: bool
    truth_flags: frozenset[str]


# --- entity universe ------------------------------------------------------------
# Deliberately confusable: shared tokens, differing only by a qualifier or a
# number. A free-text site name is genuinely hard to pin without a registry.
_PREFIX = (
    "North", "South", "East", "West", "Cedar", "Maple", "Granite", "Willow",
    "Ironwood", "Juniper", "Basalt", "Copper", "Sandstone", "Birchwood",
)
_BODY = ("Ridge", "Flats", "Bend", "Creek", "Mesa", "Hollow", "Draw", "Butte")
_FIRST = (
    "Jordan", "Jamie", "Alex", "Avery", "Casey", "Drew", "Emery", "Finley",
    "Harper", "Jesse", "Kendall", "Logan", "Morgan", "Parker", "Quinn", "Reese",
    "Rowan", "Sage", "Skyler", "Tatum", "Blake", "Corey", "Dana", "Ellis",
    "Frankie", "Gray", "Hayden", "Indigo", "Kai", "Lane", "Marlowe", "Noel",
    "Oakley", "Payton", "Riley", "Shay", "Toby", "Val", "Wren", "Zion",
)
_LAST = (
    "Smith", "Jones", "Garcia", "Nguyen", "Okafor", "Patel", "Rivera", "Novak",
    "Larsen", "Brooks", "Chen", "Dominguez", "Ellis", "Fischer", "Haddad",
    "Ibrahim", "Kowalski", "Lindqvist", "Mbeki", "Oyelaran", "Petrov", "Quintana",
    "Reyes", "Santos", "Tanaka", "Ueda", "Vargas", "Whitfield", "Yamada", "Zhao",
    "Abara", "Bergstrom", "Castillo", "Duarte", "Eriksen", "Falade", "Gruber",
    "Hollis", "Ivanov", "Jansen",
)

# Numbers used to distinguish otherwise identically-named sites.
_NUMS = tuple(range(1, 13))


@dataclass(frozen=True)
class Universe:
    sites: dict[str, str]                 # site_id -> canonical name
    site_variants: dict[str, list[str]]   # site_id -> surface forms
    drivers: dict[str, str]               # driver_id -> canonical name
    trucks: list[str]
    customers: list[str]
    collision_pairs: list[tuple[str, str]]
    # a *stable* preferred surface form per (source, site) -- drift is systematic,
    # which is what makes it learnable.
    source_site_variant: dict[tuple[str, str], str]


def site_variants(canonical: str, rng: random.Random, k: int) -> list[str]:
    """3-5 non-canonical surface forms per site, composed from named transforms.

    Four of these are *structural* (a normalizer can undo them). Five are
    *lexical* (a normalizer cannot). The split is the point: normalization buys
    you most of the easy drift and none of the hard drift, and the hard residue
    is what the alias registry has to earn.
    """
    head, _, num = canonical.rpartition(" ")
    words = head.split()

    # structural -- norm_site undoes these
    def abbrev() -> str:
        return f"{words[0][0]}. {' '.join(words[1:])} {num}"

    def hashnum() -> str:
        return f"{head} #{num}"

    def pad() -> str:
        return f"{head} {int(num):02d}"

    def suffix() -> str:
        return f"{head} {num} Pad"

    # lexical -- norm_site cannot undo these
    def upperjoin() -> str:
        return f"{''.join(words).upper()}-{num}"

    def typo() -> str:
        w = list(words[0])
        if len(w) > 3:
            w[2], w[3] = w[3], w[2]
        return f"{''.join(w)} {' '.join(words[1:])} {num}"

    def nickname() -> str:
        return f"{''.join(w[0] for w in words).upper()}{num}"

    def dropword() -> str:
        return f"{' '.join(words[1:])} {num}"

    def runtogether() -> str:
        return f"{''.join(words)}{num}"

    forms = [abbrev, hashnum, pad, suffix, upperjoin, typo, nickname, dropword, runtogether]
    rng.shuffle(forms)
    out = [f() for f in forms[:k]]
    seen: set[str] = set()
    uniq: list[str] = []
    for f in out:
        if f not in seen and f != canonical:
            seen.add(f)
            uniq.append(f)
    return uniq


def pool_sizes(cfg: Messiness) -> tuple[int, int, int]:
    """Entity pool sizes for this volume. See Messiness.scale_entities."""
    if not cfg.scale_entities:
        return cfg.n_sites, cfg.n_drivers, cfg.n_trucks
    k = max(1.0, cfg.n_loads / cfg.base_volume)
    return (
        int(round(cfg.n_sites * k)),
        int(round(cfg.n_drivers * k)),
        int(round(cfg.n_trucks * k)),
    )


def build_universe(cfg: Messiness) -> Universe:
    rng = random.Random(cfg.seed)
    n_sites, n_drivers, n_trucks = pool_sizes(cfg)

    names: list[str] = []
    seen_names: set[str] = set()
    guard = 0
    while len(names) < n_sites and guard < 100_000:
        guard += 1
        nm = f"{rng.choice(_PREFIX)} {rng.choice(_BODY)} {rng.choice(_NUMS)}"
        if nm not in seen_names:
            seen_names.add(nm)
            names.append(nm)
    sites = {f"SITE-{i:03d}": nm for i, nm in enumerate(names)}

    # Generator hygiene: a variant of one site may not normalize onto ANOTHER
    # site's name or variant. Two different sites that are literally called the
    # same thing is not a reconciliation problem, it is an unsolvable one -- no
    # mechanism can be right, so planting it would only measure the generator.
    # (It is a real hazard in the wild. It is deliberately out of scope here,
    # and the README says so.)
    from moneyscalar.normalize import norm_site as _ns

    variants: dict[str, list[str]] = {}
    lo, hi = cfg.site_spellings_per_site
    taken = {_ns(nm) for nm in sites.values()}
    for sid, canon in sites.items():
        keep = []
        for v in site_variants(canon, rng, rng.randint(lo, hi)):
            n = _ns(v)
            if n in taken:
                continue
            taken.add(n)
            keep.append(v)
        variants[sid] = keep

    # Drivers. Exactly the planted pairs may collide on (first-initial, surname);
    # every other driver's initial-key is unique. A collision that we did NOT plant
    # would surface as an unexplained hold and corrupt the false-hold accounting.
    n_pairs = max(1, int(round(cfg.p_ambiguous_driver * n_drivers)))
    drivers: dict[str, str] = {}
    collision_pairs: list[tuple[str, str]] = []
    used_keys: set[str] = set()
    used_names: set[str] = set()
    idx = 0

    for p in range(n_pairs):
        while True:
            surname = rng.choice(_LAST)
            f1, f2 = rng.sample([f for f in _FIRST if f[0] == "J"] or ["Jordan", "Jamie"], 2)
            key = f"{f1[0].casefold()} {surname.casefold()}"
            if key not in used_keys:
                used_keys.add(key)
                break
        a, b = f"DRV-{idx:03d}", f"DRV-{idx + 1:03d}"
        idx += 2
        drivers[a] = f"{f1} {surname}"
        drivers[b] = f"{f2} {surname}"
        used_names |= {drivers[a], drivers[b]}
        collision_pairs.append((a, b))

    while idx < n_drivers:
        first, last = rng.choice(_FIRST), rng.choice(_LAST)
        key = f"{first[0].casefold()} {last.casefold()}"
        nm = f"{first} {last}"
        if key in used_keys or nm in used_names:
            continue
        used_keys.add(key)
        used_names.add(nm)
        drivers[f"DRV-{idx:03d}"] = nm
        idx += 1

    trucks = [f"TRK-{i:03d}" for i in range(n_trucks)]
    customers = [f"CUST-{i}" for i in range(cfg.n_customers)]

    from moneyscalar.config import SITE_SOURCES

    # Drift is SYSTEMATIC: a source that calls SITE-014 "NRDG4" calls it that in
    # every row, forever. Systematic drift converges under a registry; pure noise
    # does not. Both are modelled -- OpsSheet also re-types its name per row --
    # but the systematic part is the majority, because that is the truth.
    srcs = sorted(SITE_SOURCES)
    ssv: dict[tuple[str, str], str] = {}
    for src in srcs:
        for sid, canon in sites.items():
            drifts = rng.random() < cfg.p_site_drift
            ssv[(src, sid)] = rng.choice(variants[sid]) if drifts and variants[sid] else canon

    # Generator hygiene #2: for every site, at least ONE source calls it by its
    # canonical name. Without this, a site whose every source uses a different
    # unresolvable nickname is not determined by the data at all -- no mechanism
    # and no human could recover it without picking up a phone, and we do not
    # model a phone. Planting it would measure the generator, not the engine.
    # This is a stated assumption, not a convenience: the site master is grounded
    # in at least one system. It is called out in the README.
    for sid, canon in sites.items():
        if all(ssv[(s, sid)] != canon for s in srcs):
            ssv[(rng.choice(srcs), sid)] = canon
    return Universe(sites, variants, drivers, trucks, customers, collision_pairs, ssv)


def _draw_flags(rng: random.Random, cfg: Messiness) -> set[str]:
    flags: set[str] = set()
    if rng.random() < cfg.p_no_photo:
        flags.add("NO_PHOTO")
    if rng.random() < cfg.p_weight_out_of_tol:
        flags.add("WEIGHT_OUT_OF_TOL")
    if rng.random() < cfg.p_rate_out_of_tol:
        flags.add("RATE_OUT_OF_TOL")
    if rng.random() < cfg.p_ambiguous_driver:
        flags.add("AMBIGUOUS_DRIVER")
    if rng.random() < cfg.p_bad_row:
        flags.add("BAD_ROW")
    if rng.random() < cfg.p_sor_absent:
        flags.add("SOR_ABSENT")
    if rng.random() < cfg.p_time_skew:
        flags.add("TIME_SKEW_ONLY")
    if rng.random() < cfg.p_dup_batch:
        flags.add("DUP_BATCH")
    if not flags:
        flags.add("CLEAN")
    return flags


def generate_truth(cfg: Messiness, week: int, uni: Universe) -> list[TrueLoad]:
    rng = random.Random((cfg.seed * 1_000_003) ^ (week * 7919))
    site_ids = list(uni.sites)
    collide = [d for pair in uni.collision_pairs for d in pair]
    clean_drivers = [d for d in uni.drivers if d not in set(collide)]

    out: list[TrueLoad] = []
    week_start = EPOCH + timedelta(weeks=week)
    wlo, whi = cfg.weight_range_lbs
    rlo, rhi = cfg.rate_range_usd

    # Tickets are globally unique by construction. A duplicate ticket would be a
    # generator artifact masquerading as an engine failure; we refuse to plant one.
    base = 100_000 + week * 1_000_000
    tickets = [f"T-{base + j}" for j in range(cfg.n_loads)]
    rng.shuffle(tickets)

    for i in range(cfg.n_loads):
        uid = f"L-{week:02d}-{i:06d}"
        sid = rng.choice(site_ids)
        flags = _draw_flags(rng, cfg)
        # SITE_DRIFT_ONLY is an OUTCOME of the systematic per-source spellings,
        # not an independent dice roll. It is true iff this load's sources will
        # disagree about what its site is called.
        if any(uni.source_site_variant[(s, sid)] != uni.sites[sid] for s in _SITE_SRC):
            flags.add("SITE_DRIFT_ONLY")
        flags.discard("CLEAN") if len(flags) > 1 else None
        if not flags:
            flags.add("CLEAN")
        # A colliding driver name is assigned ONLY to a load the truth says is
        # ambiguous. Otherwise the engine would hold loads that are genuinely fine
        # and the false-hold accounting would be measuring the generator, not the engine.
        did = rng.choice(collide) if "AMBIGUOUS_DRIVER" in flags else rng.choice(clean_drivers)
        delivered = week_start + timedelta(
            minutes=rng.randint(0, 7 * 24 * 60 - 1)
        )
        out.append(
            TrueLoad(
                load_uid=uid,
                week=week,
                site_id=sid,
                site_canonical=uni.sites[sid],
                driver_id=did,
                driver_canonical=uni.drivers[did],
                truck_id=rng.choice(uni.trucks),
                customer_id=rng.choice(uni.customers),
                true_weight_lbs=round(rng.uniform(wlo, whi), 0),
                true_rate_usd=round(rng.uniform(rlo, rhi), 2),
                true_delivered_at=delivered,
                true_ticket_no=tickets[i],
                is_genuinely_complete=frozenset(flags).isdisjoint(BLOCKING_FLAGS),
                truth_flags=frozenset(flags),
            )
        )
    return out
