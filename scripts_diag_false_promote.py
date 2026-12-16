from collections import defaultdict
from moneyscalar import db, emit, pipeline, proof, aliases
from moneyscalar.config import Messiness
from moneyscalar.truth import build_universe

for seed in (42, 7):
    c = Messiness().with_(seed=seed, n_loads=2500)
    uni = build_universe(c); conn = db.connect()
    aliases.seed(conn, uni.sites, uni.drivers)
    exp = None
    for w in (0, 1):
        truth, frames, emap, reimp, _ = emit.generate(c, w, uni)
        pipeline.run_week(conn, c, w, frames, reimp, uni.sites, (2,))
        pr = proof.check(conn, truth, emap, w)
        if not pr.false_promotes:
            print(f"seed={seed} wk={w}: clean"); continue
        by_uid = {t.load_uid: t for t in truth}
        mapping, _ = proof.map_loads(conn, emap, w)
        exp = defaultdict(set)
        for (src, sid), uid in emap.items():
            exp[uid].add((src, sid))
        for lk in pr.false_promotes:
            uid = mapping.get(lk); t = by_uid.get(uid)
            rows = conn.execute(
                'SELECT r.source, r.source_id FROM load_links k JOIN raw_rows r ON r.raw_id=k.raw_id'
                ' WHERE k.load_key=? AND k.method NOT LIKE "HOLD_%"', (lk,)).fetchall()
            linked = {(r[0], r[1]) for r in rows}
            miss = sorted(s for s, _ in (exp[uid] - linked))
            print(f"seed={seed} wk={w} {lk} flags={sorted(t.truth_flags) if t else None} "
                  f"linked={len(linked)}/{len(exp[uid])} MISSING={miss}")
    conn.close()
