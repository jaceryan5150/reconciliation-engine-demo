"""Runnable entry point — the clone-and-run surface.

Two commands:

    demo   one volume ladder, short horizon. The default. Prints the correctness
           proof and the epsilon curve, writes both to artifacts/.
    sweep  the full ladder over the full horizon. Same output, more evidence,
           more wall time.

The proof is the point, not the throughput number. `demo` exits NON-ZERO if the
gate ever promoted a load the answer key says was broken — a false promote is a
build failure here, not a metric that got worse.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path

import pandas as pd

from moneyscalar import epsilon, proof
from moneyscalar.config import Messiness, apply_overrides

ARTIFACTS = Path(__file__).resolve().parent.parent / "artifacts"


def _run(cfg: Messiness, volumes: tuple[int, ...], weeks: int):
    """Mirror epsilon.run_sweep, but keep the final volume's proof report."""
    rows: list[dict] = []
    last_proof = None
    for v in volumes:
        cells, _, last = epsilon.run_volume(cfg, v, weeks)
        rows += [asdict(c) for c in cells]
        if last is not None:
            last_proof = last[2]
    return pd.DataFrame(rows), last_proof


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="moneyscalar", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", nargs="?", default="demo", choices=["demo", "sweep"])
    p.add_argument("--volumes", type=str, default=None,
                   help="comma-separated loads/week ladder (default: 500,1000,2500,5000)")
    p.add_argument("--weeks", type=int, default=None, help="weeks per volume")
    p.add_argument("--seed", type=int, default=None, help="override the RNG seed")
    p.add_argument("--set", dest="overrides", action="append", default=[], metavar="KEY=VALUE",
                   help="override any Messiness field, repeatable (e.g. --set scale_entities=False)")
    p.add_argument("--out", type=Path, default=ARTIFACTS, help="artifact directory")
    p.add_argument("--no-write", action="store_true", help="print only; write nothing")
    a = p.parse_args(argv)

    if a.command == "demo":
        volumes, weeks = (500, 1_000, 2_500, 5_000), 3
    else:
        volumes, weeks = epsilon.VOLUMES, epsilon.WEEKS
    if a.volumes:
        volumes = tuple(int(x) for x in a.volumes.split(","))
    if a.weeks:
        weeks = a.weeks

    cfg = Messiness()
    if a.seed is not None:
        cfg = cfg.with_(seed=a.seed)
    if a.overrides:
        cfg = apply_overrides(cfg, a.overrides)

    print(f"moneyscalar {a.command} — volumes={volumes} weeks={weeks} seed={cfg.seed}")
    print("synthetic data with planted ground truth; no client data is present.\n")

    t0 = time.perf_counter()
    df, rep = _run(cfg, volumes, weeks)
    wall = time.perf_counter() - t0

    print("=" * 72)
    print("CORRECTNESS CHECK — largest volume, final week")
    print("=" * 72)
    if rep is not None:
        print(proof.render(rep))
    else:
        print("  (no verification report produced)")

    print()
    print("=" * 72)
    print("EPSILON — human touches per load, by volume and week")
    print("=" * 72)
    print(epsilon.epsilon_table(df))
    print()
    lr = epsilon.leverage_report(df)
    print(epsilon.render_leverage(lr))
    print(f"\nwall: {wall:.1f}s")

    false_promotes = int(df["false_promotes"].sum())

    if not a.no_write:
        a.out.mkdir(parents=True, exist_ok=True)
        df.to_csv(a.out / "epsilon.csv", index=False)
        (a.out / "leverage.json").write_text(json.dumps(asdict(lr), indent=2) + "\n")
        if rep is not None:
            (a.out / "proof.txt").write_text(proof.render(rep) + "\n")
        (a.out / "run.json").write_text(json.dumps({
            "command": a.command, "volumes": list(volumes), "weeks": weeks,
            "seed": cfg.seed, "wall_seconds": round(wall, 1),
            "false_promotes_total": false_promotes,
            "false_holds_total": int(df["false_holds"].sum()),
            "identity_collisions_total": int(df["identity_collisions"].sum()),
        }, indent=2) + "\n")
        print(f"artifacts -> {a.out}")

    # A false promote is a build failure, not a worse number.
    if false_promotes:
        print(f"\nFAIL: {false_promotes} false promote(s) — the gate cleared a load the "
              f"answer key says was broken.", file=sys.stderr)
        return 1
    print("\nPASS: zero false promotes across every volume and week.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
