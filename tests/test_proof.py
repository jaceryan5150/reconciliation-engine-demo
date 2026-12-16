"""The proof harness as a test — the exit code IS the assertion.

`moneyscalar demo` exits 0 only when the gate promoted zero loads the planted
answer key says were broken (a "false promote"), and non-zero the instant it
promotes even one. These tests pin that contract on two disclosed seeds:

  - default seed 1729 -> 0 false promotes -> rc 0   (PASS)
  - seed 42           -> 1 false promote  -> rc != 0 (the disclosed open path,
                         see README "Known limits" section 1)

Slow (~90s per run) but deterministic — the draws are seeded. `--no-write` keeps
the runs from touching artifacts/.
"""

from moneyscalar.__main__ import main


def test_default_seed_promotes_zero_broken_loads_and_exits_zero():
    rc = main(["demo", "--no-write"])
    assert rc == 0, "default seed 1729 must promote zero broken loads (rc 0)"


def test_seed_42_leaks_the_disclosed_false_promote_and_exits_nonzero():
    rc = main(["demo", "--seed", "42", "--no-write"])
    assert rc != 0, (
        "seed 42 has one disclosed false promote — the gate must FAIL with a "
        "non-zero exit code, not silently pass"
    )
