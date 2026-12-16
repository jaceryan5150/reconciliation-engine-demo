"""All tunables. The messiness parameters live here and nowhere else."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

SOURCES = (
    "SystemOfRecord",
    "DriverSubmission",
    "OpsSheet",
    "ShipperFeed",
    "CarrierExport",
)

# Resolution order = DESCENDING KEY STRENGTH. This is not cosmetic.
#   SystemOfRecord    clean ticket        -- establishes the spine
#   DriverSubmission  ticket (OCR-noised) -- resolves onto the spine
#   OpsSheet          ticket + site       -- gives the load its site
#   CarrierExport     driver + site       -- driver is a strong key (60 of them)
#   ShipperFeed       site + weight only  -- the WEAKEST key, so it goes LAST
# Resolving the weakest source first means matching it against loads that do not
# yet know their own site -- which mis-links it, and then teaches the registry
# the wrong spelling from the wrong load. Order is a correctness property here.
RESOLVE_ORDER = (
    "SystemOfRecord",
    "DriverSubmission",
    "OpsSheet",
    "CarrierExport",
    "ShipperFeed",
)

# Resolution runs to a FIXPOINT: a row held in one pass is retried once the rest
# of the week's evidence has landed and the loads know more about themselves.
MAX_RESOLVE_PASSES = 3

# A spelling is registered when >= this many INDEPENDENT loads agree on the same
# surface -> entity mapping. One load's say-so is an anecdote; a wrong alias
# learned from one mis-attached row is a confidently-wrong answer the registry
# will then repeat forever, on every future load, at every volume.
ALIAS_CORROBORATION = 2

TICKET_SOURCES = frozenset({"SystemOfRecord", "DriverSubmission", "OpsSheet"})
SITE_SOURCES = frozenset({"ShipperFeed", "CarrierExport", "OpsSheet"})

# --- identity ladder thresholds -------------------------------------------------
AUTO_THRESHOLD = 0.90
AMBIG_MARGIN = 0.06
HOLD_FLOOR = 0.70

# A site surface form that the registry does not know is only ever *half*
# trusted, no matter how good the string similarity looks. This cap is the
# reason an unregistered spelling costs a human touch -- and the reason
# registering it (once) makes that touch never happen again.
UNVERIFIED_SURFACE_CAP = 0.50

# Site resolution: fuzzy auto-resolve only on a high, unrivalled match.
SITE_FUZZY_AUTO = 0.95
SITE_FUZZY_MARGIN = 0.05
SITE_FUZZY_FLOOR = 0.60

# A human reviewer registers a surface form only when the evidence clusters on
# exactly ONE entity. Without a corroborating source on the same load, that means
# an overwhelming string winner (an obvious typo) -- never a plausible guess.
HUMAN_ALIAS_MIN_RATIO = 0.90
HUMAN_ALIAS_MIN_MARGIN = 0.12

TOUCHES_PER_FTE_WEEK = 400

BLOCKING_FLAGS = frozenset(
    {
        "NO_PHOTO",
        "WEIGHT_OUT_OF_TOL",
        "RATE_OUT_OF_TOL",
        "AMBIGUOUS_DRIVER",
        "BAD_ROW",
        "SOR_ABSENT",
    }
)
BENIGN_FLAGS = frozenset({"CLEAN", "SITE_DRIFT_ONLY", "TIME_SKEW_ONLY", "DUP_BATCH"})

OCR_CONFUSIONS: dict[str, str] = {
    "0": "O",
    "O": "0",
    "1": "I",
    "I": "1",
    "5": "S",
    "S": "5",
    "8": "B",
    "B": "8",
    "2": "Z",
    "Z": "2",
}

# Equivalence classes used to build an OCR-invariant ticket key.
OCR_CLASSES: tuple[str, ...] = ("0OD", "1IL", "5S", "8B", "2Z")

PLACEHOLDERS = frozenset({"", "TBD", "N/A", "NA", "-", "?", "NULL", "NONE", "."})

DATE_FORMATS: dict[str, str] = {
    "ShipperFeed": "%Y-%m-%dT%H:%M:%SZ",
    "CarrierExport": "%m/%d/%Y %H:%M",
    "DriverSubmission": "%d-%b-%Y %I:%M %p",
    "SystemOfRecord": "%Y-%m-%d %H:%M:%S",
    "OpsSheet": "%m/%d/%y",  # date only -- the hour is LOST at the source
}

WEIGHT_UNITS: dict[str, str] = {
    "ShipperFeed": "lb",
    "CarrierExport": "lb",
    "DriverSubmission": "lb",
    "SystemOfRecord": "lb",
    "OpsSheet": "ton",  # short tons, 2dp -> rounding drift
}

ZIP_FORMATS: dict[str, str] = {
    "ShipperFeed": "zip5",
    "OpsSheet": "zip9",
    "CarrierExport": "zip5-int",
}

# Fields excluded from the content fingerprint: they are bookkeeping, not business.
NOISE_FIELDS: dict[str, frozenset[str]] = {
    "ShipperFeed": frozenset({"shipper_load_no"}),
    "CarrierExport": frozenset({"carrier_ref", "batch_id"}),
    "DriverSubmission": frozenset({"submission_id"}),
    "SystemOfRecord": frozenset({"sor_id"}),
    "OpsSheet": frozenset({"row_no"}),
}

# Fuzzy composite weights. Components that are not comparable for a given
# (source, load) pair are dropped and the remainder renormalized.
#
# Weight outranks date, which is the opposite of the obvious ordering, and it is
# deliberate. A field's weight in the composite should track its PRECISION, not
# its intuitive importance. In this domain the delivery timestamp is the single
# noisiest field we have -- billing lags by hours, the cab clock is skewed by
# hours, the sheet loses the hour entirely -- while the planned weight agrees to
# ~100 lb across every system that reports it. Weighting the noisy field heavily
# means the CORRECT load scores only ~0.89 on date, which leaves exactly enough
# room for a near-twin at the same site to come inside the ambiguity margin and
# force a hold that nothing can ever learn away. Match the estimator to the noise.
FUZZY_WEIGHTS: dict[str, float] = {
    "site": 0.34,
    "driver": 0.24,
    "weight": 0.22,
    "date": 0.12,
    "customer": 0.08,
}

# Denominator for the weight-proximity term, as a multiple of the gate tolerance.
# Tight, because the signal is tight: two systems weighing the same load agree to
# ~100 lb, so a 500 lb gap is already most of the way to "a different load".
WEIGHT_PROX_SCALE = 2.0


@dataclass(frozen=True)
class Messiness:
    # --- volume / time ---
    n_loads: int = 500
    n_weeks: int = 1
    seed: int = 1729

    # --- entity pools (per BASE_VOLUME loads/week; see scale_entities) ---
    n_sites: int = 40
    n_drivers: int = 60
    n_trucks: int = 25
    n_customers: int = 8
    site_spellings_per_site: tuple[int, int] = (3, 5)

    # An operation running 10x the loads runs them through more sites, with more
    # drivers -- the fleet grows with the business. Holding the pools FIXED while
    # volume 10x's does not measure verification cost; it measures entity-collision
    # density, which is a different and genuinely unlearnable problem: at 40 sites
    # and 5,000 loads/week you get 18 loads per site per DAY, and two of them at
    # the same site, same hour, similar weight are not distinguishable by any
    # mechanism or any human from the data given. Holding them is then CORRECT,
    # epsilon rises, and the curve says nothing about the thesis.
    #
    # Set this False to see that. It is a real result and the README reports it.
    scale_entities: bool = True
    base_volume: int = 500

    # --- planted truth-flag rates ---
    p_no_photo: float = 0.10
    p_weight_out_of_tol: float = 0.04
    p_rate_out_of_tol: float = 0.03
    p_ambiguous_driver: float = 0.02
    p_bad_row: float = 0.015
    p_sor_absent: float = 0.05
    p_site_drift: float = 0.55
    p_time_skew: float = 0.45
    p_dup_batch: float = 0.06

    # --- per-source presence ---
    p_present_shipperfeed: float = 0.99
    p_present_carrierexport: float = 0.97
    p_present_driversubmission: float = 1.0
    p_present_systemofrecord: float = 0.95
    p_present_opssheet: float = 0.88

    # --- drift magnitudes ---
    weight_in_tol_sigma_lbs: float = 80.0
    weight_out_of_tol_lbs: tuple[float, float] = (1500.0, 6000.0)
    weight_tolerance_lbs: float = 500.0
    rate_in_tol_pct: float = 0.0015
    rate_out_of_tol_pct: tuple[float, float] = (0.06, 0.30)
    rate_tolerance_pct: float = 0.01
    time_skew_hours: tuple[float, float] = (0.5, 9.0)
    time_tolerance_hours: float = 12.0

    # --- text noise ---
    p_ocr_noise_ticket: float = 0.18
    p_typo_opssheet: float = 0.22
    p_case_mangle: float = 0.30
    p_extra_whitespace: float = 0.25
    p_driver_initials: float = 0.35
    p_placeholder: float = 0.01

    # --- load physicals ---
    weight_range_lbs: tuple[float, float] = (20_000.0, 48_000.0)
    rate_range_usd: tuple[float, float] = (800.0, 4_500.0)

    # --- matcher tolerances (deliberately looser than the GATE's) ---
    match_time_window_hours: float = 24.0

    ocr_confusions: dict[str, str] = field(default_factory=lambda: dict(OCR_CONFUSIONS))
    date_formats: dict[str, str] = field(default_factory=lambda: dict(DATE_FORMATS))
    weight_units: dict[str, str] = field(default_factory=lambda: dict(WEIGHT_UNITS))
    zip_formats: dict[str, str] = field(default_factory=lambda: dict(ZIP_FORMATS))

    def with_(self, **kw: Any) -> "Messiness":
        return replace(self, **kw)


def apply_overrides(cfg: Messiness, pairs: list[str]) -> Messiness:
    """`--set n_loads=2000 --set seed=7` -> a new Messiness."""
    out: dict[str, Any] = {}
    for p in pairs:
        k, _, v = p.partition("=")
        cur = getattr(cfg, k)
        if isinstance(cur, bool):
            out[k] = v.lower() in ("1", "true", "yes")
        elif isinstance(cur, int):
            out[k] = int(v)
        elif isinstance(cur, float):
            out[k] = float(v)
        else:
            out[k] = v
    return cfg.with_(**out)
