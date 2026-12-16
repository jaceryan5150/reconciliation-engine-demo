# Reconciliation Engine

**A reconciliation engine with a hard completeness gate — and verified correctness against planted ground truth.** (Package and CLI: `moneyscalar`.)

Six systems each hold a partial, differently-spelled version of the same economic event. A person
reconciles them by hand, every morning. This is that person, converted into a mechanism — and, more
importantly, the apparatus that _verifies_ the mechanism is _correct_ rather than merely _performant_.

> **All data here is synthetic, with truth planted by the generator.** No client data is present, and
> none is required. That is the point: because the answer key is known, this can claim **correctness**
> ("the loads it held were exactly the ones it should have held"), not just **performance**
> ("96% matched"). Performance is a sentence anyone can produce.

---

## Run it

```bash
git clone https://github.com/jaceryan5150/reconciliation-engine-demo && cd reconciliation-engine-demo
python -m venv .venv && . .venv/bin/activate
pip install -e .
moneyscalar demo
```

`demo` runs a volume ladder (500 → 5,000 loads/week) and prints the correctness check and the epsilon
curve. **~70 seconds.** Artifacts land in `artifacts/`.

```bash
moneyscalar sweep                        # full horizon (6 weeks) — the real curve
moneyscalar demo --volumes 500 --weeks 2 # fast path, ~1 second
moneyscalar demo --set scale_entities=False   # see §Known limits
moneyscalar demo --seed 42               # different draw
```

**The exit code is the assertion.** A false promote — the gate clearing a load the answer key says was
broken — exits non-zero. It is a build failure, not a metric that got worse.

---

## What it actually does

| Module                                        | Job                                                                                                                                        |
| --------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| `emit.py` · `truth.py`                        | Generate six disagreeing feeds from a known answer key — misspelled sites, OCR-confusable tickets, skewed timestamps, duplicate re-imports |
| `normalize.py` · `identity.py` · `aliases.py` | Resolve identity deterministically; **learn** each human resolution so the same disagreement never re-surfaces                             |
| `detectors.py`                                | Find field-level disagreement across the feeds                                                                                             |
| `gate.py`                                     | The hard completeness gate — **AND, not weighted**                                                                                         |
| `review.py` · `clearing.py`                   | Human review of held loads; clear what passed                                                                                              |
| `proof.py`                                    | Score every decision against the answer key — the scorer. Imports `truth`; the resolve → gate → clear decision path never does                                                   |
| `epsilon.py`                                  | Measure human-touches-per-load as volume and time increase                                                                                 |

### The gate is the design

```
AND, not weighted. No score. No "nine of ten is close enough."
One failed check is a HELD load.
```

A perfectly-agreeing load with **no bill of lading is still held**. That is deliberate: softening it is
precisely the failure the artifact exists to refuse.

### The proof is the product

_Illustrative shape — the constants below are from a smaller run and are not a literal
transcript of the default `demo` (which reports lower auto-match and larger held-by-cause
counts at n=5,000). Run `moneyscalar demo` for the current figures. The point is the
columns — refused-and-were-those-the-right-loads — not the constants._

```
auto-match rate       64.8%
FALSE PROMOTES           0   <-- the hard gate
held-correctly-by-cause:
   AMBIGUOUS_DRIVER   15 / 15  (100.0%)  <-- refused to guess, every time
   NO_PHOTO           44 / 44  (100.0%)
   WEIGHT_OUT_OF_TOL  16 / 16  (100.0%)
```

Anyone can report a match rate. This reports **which loads it refused, and whether those were the right
ones** — checkable because the truth was planted.

---

## Known limits — stated, not buried

### 1. The gate's guarantee is conditional on linkage — one path closed, at least one still open

Kept in full, because the diagnosis is more useful than the fix — and because the fix turned out to be
partial, which is the more instructive result.

> **Status: OPEN.** `false_promotes == 0` holds on seed 1729 for every tested volume, and on seed 2026.
> It **fails on seeds 42 and 7** (1 false promote each at n=2,500–5,000). The mechanism described below
> is real and is closed; it is **not the only path**. Do not state `false_promotes == 0` as an
> unconditional property.

**Found (2026-07-26, first run after the package was made runnable).** Seed 1729, `demo`,
4 volumes × 3 weeks, 24,682 loads: **7 false promotes** — 0 at n=500 and n=1,000, then 4 at n=2,500
and 3 at n=5,000. A rate of 0.025%, appearing only at density.

**First hypothesis, tested and rejected.** The obvious explanation was that these were artifacts of
the proof's majority-vote load mapping — identity collisions welding two loads into one. Of the 3
false promotes at n=2,500 week 0, **0 were in the collision set.** Not the cause.

**Actual mechanism.** All three had an identical signature: blocking flag `WEIGHT_OUT_OF_TOL`,
**4 of 5 source rows linked**, and the missing source was **always `CarrierExport`** — which carries
`scale_weight_lbs`, the row holding the planted defect. At higher entity density the resolver failed
to link it; the four surviving sources agreed with each other; and the gate correctly found no
disagreement **in the view it was handed**.

**So the gate was never wrong.** Its guarantee was silently _conditional on linkage being complete_,
and nothing enforced that precondition. Four witnesses agreeing is not agreement when there were five.

**The fix, and the principle.** A check whose required evidence is absent is **unverifiable**, and
unverifiable is a distinct state from verified-clean — it holds. `gate.py` now carries a
`REQUIRED_EVIDENCE` map and a `weight_evidence_present` requirement alongside the existing
`present_in_sor` source-presence check.

**Result:** `false_promotes` **7 → 0** across every volume and week. The cost is honest and stated:
`false_holds` rose 11,152 → 11,421 (**+269, +2.4%**). More conservative holds bought an unconditional
guarantee, which is the correct trade for this artifact.

**The seed sweep was then run, and it failed.** Seeds 42 and 7 each still produce **1 false promote**
at n=2,500–5,000; seed 2026 is clean. So the `CarrierExport`/weight path is genuinely closed, but it
was **not the only path** — the fix generalizes to the mechanism, not to the defect class.

**What that means, stated plainly:** the correct reading is not "the gate leaked and was fixed." It is
**"the gate's guarantee is conditional on linkage completeness, and only one of the conditions has
been enforced so far."** `REQUIRED_EVIDENCE` currently names one source for one check. The general
form — every detector declaring the evidence base it requires, and the gate holding whenever that base
is incomplete — is the actual fix and is **not implemented**.

**Why this is in the README rather than a commit message:** the defect existed for as long as the
package was unrunnable, and the _first_ run surfaced it. An artifact nobody can execute cannot
contradict its own claims. That is the argument for shipping runnable demos, and it cost 7 false
promotes to make.

### 2. `epsilon` needs the full horizon

`demo` runs 3 weeks and reports leverage ≈ 1.2×, because the alias registry has not converged. The
designed horizon is 6 weeks (`moneyscalar sweep`). A short run understates the thesis — reported here
so the default is not mistaken for the result.

### 3. `ε` does not reach zero, and claiming it would be a lie

Roughly a fifth of loads carry a genuinely irreducible human touch: no BOL exists, a real weight
dispute, two drivers the text cannot distinguish. The mechanism removes the **learnable** mass, not the
world's mess.

### 4. Entity pools scale with volume by default

`scale_entities=True` grows sites and drivers with load count, because a real operation running 10×
the volume runs it through more sites. Set it `False` and `ε` rises — correctly. At 40 sites and 5,000
loads/week, two loads at the same site, same hour, similar weight are not distinguishable by any
mechanism _or any human_ from the data given. Holding them is the right answer, and the curve then
measures entity-collision density rather than verification cost.

### 5. Synthetic proves design, not accuracy

This proves the **mechanism handles the hard shapes correctly**, because the worst case can be
constructed rather than waited for. It is **not** an accuracy claim about any production system, and
must not be read as one.

---

## Why this exists

Every operation has a moment where **the money becomes true** — a physical event converted into a
billable, collectible fact. In most operations that conversion is a person, reconciling disagreeing
sources daily. They are invisible, load-bearing, and unscaled.

Converting that person into a mechanism changes the cost structure:

- **Manual:** `V(n) = c·n` — linear. Every increment of volume buys an increment of back-office.
- **Mechanized:** `V(n) = F + ε·n` — a fixed build cost, then near-zero marginal verification.

When `ε` falls, the business can multiply volume without multiplying back-office. That is the scalar.

The three disciplines that make it trustworthy — **hold, don't guess** · **learn the resolution** ·
**surface only the disagreement** — are all visible in the code above, and the gate is the first one.

---

## License

MIT.
