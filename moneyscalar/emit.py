"""PART 1b -- turn planted truth into five mutually-disagreeing sources.

The fidelity of the mess is the whole artifact. Drift here is *systematic per
source* (a stable preferred spelling per source per site), because that is how
it behaves in the wild -- and because systematic drift is learnable while pure
noise is not. Both are modelled; the systematic part is the majority.
"""

from __future__ import annotations

import hashlib
import random
from datetime import timedelta

import pandas as pd

from moneyscalar.config import DATE_FORMATS, Messiness
from moneyscalar.truth import TrueLoad, Universe

EmitMap = dict[tuple[str, str], str]  # (source, source_id) -> load_uid


def _mangle(s: str, rng: random.Random, cfg: Messiness) -> str:
    if rng.random() < cfg.p_case_mangle:
        s = s.upper() if rng.random() < 0.5 else s.lower()
    if rng.random() < cfg.p_extra_whitespace:
        s = f"  {s} "
    return s


def _ocr(s: str, rng: random.Random, cfg: Messiness) -> str:
    """Bidirectional, non-idempotent character confusion on a ticket."""
    out = []
    for ch in s:
        alt = cfg.ocr_confusions.get(ch)
        if alt and rng.random() < 0.45:
            out.append(alt)
        else:
            out.append(ch)
    return "".join(out)


def _typo(s: str, rng: random.Random) -> str:
    if len(s) < 4:
        return s
    i = rng.randrange(len(s) - 1)
    lst = list(s)
    lst[i], lst[i + 1] = lst[i + 1], lst[i]
    return "".join(lst)


def _site_text(src: str, t: TrueLoad, uni: Universe, rng: random.Random, cfg: Messiness) -> str:
    surface = uni.source_site_variant[(src, t.site_id)]
    if src == "OpsSheet" and rng.random() < cfg.p_typo_opssheet:
        surface = _typo(surface, rng)  # a human typing it fresh, badly
    return _mangle(surface, rng, cfg)


def _driver_text(t: TrueLoad, rng: random.Random, cfg: Messiness, force_initials: bool) -> str:
    first, last = t.driver_canonical.split(" ", 1)
    if force_initials or rng.random() < cfg.p_driver_initials:
        return _mangle(f"{first[0]}. {last}", rng, cfg)
    return _mangle(t.driver_canonical, rng, cfg)


def _fmt(dt, src: str) -> str:
    return dt.strftime(DATE_FORMATS[src])


def _sha(*parts: object) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def emit(cfg: Messiness, week: int, truth: list[TrueLoad], uni: Universe):
    """-> ({source: DataFrame}, emit_map, reimport_df)"""
    rng = random.Random((cfg.seed * 31) ^ (week * 104_729) ^ 0xBEEF)
    emap: EmitMap = {}

    sf, ce, ds, sor, ops = [], [], [], [], []
    reimport: list[dict] = []

    wlo, whi = cfg.weight_out_of_tol_lbs
    plo, phi = cfg.rate_out_of_tol_pct
    tlo, thi = cfg.time_skew_hours

    for idx, t in enumerate(truth):
        skew = timedelta(hours=rng.uniform(tlo, thi)) if "TIME_SKEW_ONLY" in t.truth_flags else timedelta(0)
        amb = "AMBIGUOUS_DRIVER" in t.truth_flags
        bad = "BAD_ROW" in t.truth_flags

        w_true = t.true_weight_lbs
        w_carrier = w_true + rng.gauss(0, cfg.weight_in_tol_sigma_lbs)
        if "WEIGHT_OUT_OF_TOL" in t.truth_flags:
            w_carrier = w_true + rng.choice([-1, 1]) * rng.uniform(wlo, whi)

        r_billed = t.true_rate_usd * (1 + rng.gauss(0, cfg.rate_in_tol_pct))
        if "RATE_OUT_OF_TOL" in t.truth_flags:
            r_billed = t.true_rate_usd * (1 + rng.choice([-1, 1]) * rng.uniform(plo, phi))

        # A planted defect must actually reach a source, or it is not a defect --
        # it is an unobservable, and holding for it would be clairvoyance, not
        # reconciliation. So the source that CARRIES a defect is always emitted.
        need_sf = "RATE_OUT_OF_TOL" in t.truth_flags
        need_ce = "WEIGHT_OUT_OF_TOL" in t.truth_flags
        need_ops = bad

        # --- ShipperFeed --------------------------------------------------
        if need_sf or rng.random() < cfg.p_present_shipperfeed:
            sid_ = f"SF-{week}-{idx:06d}"
            sf.append(
                dict(
                    shipper_load_no=sid_,
                    site_text=_site_text("ShipperFeed", t, uni, rng, cfg),
                    customer_code=t.customer_id,
                    planned_weight_lbs=round(w_true + rng.gauss(0, cfg.weight_in_tol_sigma_lbs), 1),
                    rate_usd=round(t.true_rate_usd, 2),
                    delivered_at_text=_fmt(t.true_delivered_at, "ShipperFeed"),
                    dest_zip=f"{70000 + hash(t.site_id) % 9999:05d}",
                )
            )
            emap[("ShipperFeed", sid_)] = t.load_uid

        # --- CarrierExport --------------------------------------------------
        if need_ce or rng.random() < cfg.p_present_carrierexport:
            cid = f"CE-{week}-{idx:06d}"
            row = dict(
                carrier_ref=cid,
                site_text=_site_text("CarrierExport", t, uni, rng, cfg),
                driver_name_text=_driver_text(t, rng, cfg, force_initials=amb),
                truck_text=t.truck_id,
                scale_weight_lbs=round(w_carrier, 1),
                delivered_at_text=_fmt(t.true_delivered_at + skew, "CarrierExport"),
                batch_id=f"CE-w{week}",
            )
            ce.append(row)
            emap[("CarrierExport", cid)] = t.load_uid

            if "DUP_BATCH" in t.truth_flags:
                # a re-export: fresh id, fresh timestamp, 1-2 fields lightly perturbed.
                # (source, source_id) uniqueness does NOT catch this.
                dup = dict(row)
                dup["carrier_ref"] = f"CE-{week}-{idx:06d}-R"
                dup["batch_id"] = f"RE-IMPORT-w{week}"
                if rng.random() < 0.5:
                    dup["scale_weight_lbs"] = round(w_carrier + rng.uniform(-40, 40), 1)
                reimport.append(dup)
                emap[("CarrierExport", dup["carrier_ref"])] = t.load_uid

        # --- DriverSubmission (absent iff NO_PHOTO) ---------------------------
        if "NO_PHOTO" not in t.truth_flags and rng.random() < cfg.p_present_driversubmission:
            dsid = f"DS-{week}-{idx:06d}"
            tk = t.true_ticket_no
            if rng.random() < cfg.p_ocr_noise_ticket:
                tk = _ocr(tk, rng, cfg)
            ds.append(
                dict(
                    submission_id=dsid,
                    ticket_no_text=tk,
                    driver_name_text=_driver_text(t, rng, cfg, force_initials=amb),
                    photo_url=f"https://photos.invalid/{t.load_uid[-6:]}.jpg",
                    photo_sha256=_sha(t.load_uid, "photo"),
                    submitted_at_text=_fmt(t.true_delivered_at + skew, "DriverSubmission"),
                )
            )
            emap[("DriverSubmission", dsid)] = t.load_uid

        # --- SystemOfRecord (absent iff SOR_ABSENT) ---------------------------
        if "SOR_ABSENT" not in t.truth_flags and rng.random() < cfg.p_present_systemofrecord:
            sorid = f"SOR-{week}-{idx:06d}"
            sor.append(
                dict(
                    sor_id=sorid,
                    ticket_no_text=t.true_ticket_no,
                    billed_weight_lbs=round(w_true + rng.gauss(0, cfg.weight_in_tol_sigma_lbs), 1),
                    billed_rate_usd=round(r_billed, 2),
                    billed_at_text=_fmt(t.true_delivered_at + timedelta(hours=rng.uniform(1, 6)), "SystemOfRecord"),
                    status="BILLED",
                )
            )
            emap[("SystemOfRecord", sorid)] = t.load_uid

        # --- OpsSheet ---------------------------------------------------------
        if need_ops or rng.random() < cfg.p_present_opssheet:
            rid = f"OPS-{week}-{idx:06d}"
            wt_text = f"{w_true / 2000.0:.2f}"
            rate_text = f"${t.true_rate_usd:,.2f}"
            ticket_text = t.true_ticket_no if (bad or rng.random() > 0.06) else ""
            drv = _driver_text(t, rng, cfg, force_initials=amb)
            if bad:
                # genuine garbage in a required field
                pick = rng.choice(["weight", "driver", "rate"])
                if pick == "weight":
                    wt_text = rng.choice(["TBD", "", "N/A"])
                elif pick == "driver":
                    drv = rng.choice(["TBD", "-", ""])
                else:
                    rate_text = rng.choice(["TBD", "?"])
            elif rng.random() < cfg.p_placeholder:
                drv = "TBD"
            ops.append(
                dict(
                    row_no=rid,
                    site_text=_site_text("OpsSheet", t, uni, rng, cfg),
                    driver_text=drv,
                    ticket_text=ticket_text,
                    weight_tons_text=wt_text,
                    rate_text=rate_text,
                    date_text=_fmt(t.true_delivered_at + skew, "OpsSheet"),
                    notes="",
                )
            )
            emap[("OpsSheet", rid)] = t.load_uid

    frames = {
        "SystemOfRecord": pd.DataFrame(sor),
        "DriverSubmission": pd.DataFrame(ds),
        "OpsSheet": pd.DataFrame(ops),
        "ShipperFeed": pd.DataFrame(sf),
        "CarrierExport": pd.DataFrame(ce),
    }
    return frames, emap, pd.DataFrame(reimport)


def generate(cfg: Messiness, week: int, uni: Universe | None = None):
    """Returns (truth, {source: df}, emit_map, reimport_df, universe)."""
    from moneyscalar.truth import build_universe, generate_truth

    uni = uni or build_universe(cfg)
    truth = generate_truth(cfg, week, uni)
    frames, emap, reimp = emit(cfg, week, truth, uni)
    return truth, frames, emap, reimp, uni
