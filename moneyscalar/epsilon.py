"""PART 3 -- the epsilon harness. Two axes: volume and time."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

from moneyscalar import aliases, db, emit, pipeline, proof
from moneyscalar.config import TOUCHES_PER_FTE_WEEK, Messiness
from moneyscalar.truth import build_universe

VOLUMES = (500, 1_000, 2_500, 5_000)
WEEKS = 6
REIMPORT_WEEKS = (2,)


@dataclass(frozen=True)
class Cell:
    volume: int
    week: int
    loads_total: int
    auto_resolved: int
    human_touches: int
    touches_per_load: float
    aliases_total: int
    aliases_learned: int
    false_promotes: int
    false_holds: int
    identity_collisions: int
    cleared: int
    cleared_usd: float
    wall_ms: float


def run_volume(cfg: Messiness, volume: int, weeks: int, keep_conn: bool = False):
    """A fresh DB and a fresh (SEED-only) registry per volume. Nothing carries over."""
    c = cfg.with_(n_loads=volume)
    uni = build_universe(c)
    conn = db.connect()
    aliases.seed(conn, uni.sites, uni.drivers)

    cells: list[Cell] = []
    last = None
    for week in range(weeks):
        t0 = time.perf_counter()
        truth, frames, emap, reimp, _ = emit.generate(c, week, uni)
        wr = pipeline.run_week(conn, c, week, frames, reimp, uni.sites, REIMPORT_WEEKS)
        pr = proof.check(conn, truth, emap, week)
        wall = (time.perf_counter() - t0) * 1000.0
        cells.append(
            Cell(
                volume=volume, week=week,
                loads_total=wr.loads_total,
                auto_resolved=wr.loads_total - wr.human_touches,
                human_touches=wr.human_touches,
                touches_per_load=wr.human_touches / max(1, wr.loads_total),
                aliases_total=wr.aliases_total,
                aliases_learned=wr.aliases_learned,
                false_promotes=len(pr.false_promotes),
                false_holds=len(pr.false_holds),
                identity_collisions=len(pr.identity_collisions),
                cleared=wr.cleared,
                cleared_usd=round(wr.cleared_usd, 2),
                wall_ms=round(wall, 1),
            )
        )
        last = (truth, emap, pr)
        conn.executemany(
            "INSERT INTO run_metrics (run_id, volume, week, loads_total, auto_resolved,"
            " human_touches, aliases_total, aliases_learned_this_week, promoted, cleared, held,"
            " false_promotes, false_holds, wall_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(
                f"v{volume}", volume, week, wr.loads_total, wr.loads_total - wr.human_touches,
                wr.human_touches, wr.aliases_total, wr.aliases_learned, wr.promoted, wr.cleared,
                wr.held, len(pr.false_promotes), len(pr.false_holds), wall,
            )],
        )
    conn.commit()
    if keep_conn:
        return cells, conn, last
    conn.close()
    return cells, None, last


def run_sweep(cfg: Messiness, volumes=VOLUMES, weeks: int = WEEKS) -> pd.DataFrame:
    rows: list[dict] = []
    for v in volumes:
        cells, _, _ = run_volume(cfg, v, weeks)
        rows += [asdict(c) for c in cells]
    return pd.DataFrame(rows)


@dataclass(frozen=True)
class LeverageReport:
    c: float
    e: float
    F: float
    leverage: float
    n_at_10x: int
    touches_naive: float
    touches_mech: float
    fte_naive: float
    fte_mech: float
    epsilon_drop_pct: float


def leverage_report(df: pd.DataFrame) -> LeverageReport:
    term = df["week"].max()
    tail = df[df["week"] == term].sort_values("volume")
    e, F = np.polyfit(tail["volume"].to_numpy(float), tail["human_touches"].to_numpy(float), 1)

    w0 = df[df["week"] == 0]
    c = float((w0["human_touches"].sum()) / max(1, w0["loads_total"].sum()))

    n = int(tail["volume"].max())
    naive = c * n
    mech = F + e * n
    return LeverageReport(
        c=float(c), e=float(e), F=float(F),
        leverage=float(c / e) if e > 0 else float("inf"),
        n_at_10x=n,
        touches_naive=float(naive), touches_mech=float(mech),
        fte_naive=float(naive / TOUCHES_PER_FTE_WEEK),
        fte_mech=float(mech / TOUCHES_PER_FTE_WEEK),
        epsilon_drop_pct=float(100.0 * (c - e) / c) if c else 0.0,
    )


def render_leverage(lr: LeverageReport) -> str:
    return "\n".join(
        [
            f"  naive     V(n) = {lr.c:.2f}*n" + " " * 8 + f"-> at n={lr.n_at_10x}: {lr.touches_naive:.0f} touches -> {lr.fte_naive:5.1f} FTE",
            f"  mechanism V(n) = {lr.F:.0f} + {lr.e:.2f}*n   -> at n={lr.n_at_10x}: {lr.touches_mech:.0f} touches -> {lr.fte_mech:5.1f} FTE",
            f"  leverage  c/e = {lr.leverage:.1f}x" + " " * 10 + f"-> epsilon fell {lr.epsilon_drop_pct:.0f}% while volume rose 10x",
            "  ---",
            "  Note: e does not reach 0. A fifth of loads carry a genuinely irreducible human",
            "  touch (no BOL exists; a real weight dispute; two drivers the text cannot tell",
            "  apart). The mechanism removes the LEARNABLE mass, not the world's mess.",
            "  Claiming e=0 would be a lie.",
            f"  (TOUCHES_PER_FTE_WEEK = {TOUCHES_PER_FTE_WEEK}, stated assumption.)",
        ]
    )


def epsilon_table(df: pd.DataFrame) -> str:
    p = df.pivot(index="week", columns="volume", values="touches_per_load").round(3)
    p.columns = [f"n={c}" for c in p.columns]
    return p.to_markdown()
