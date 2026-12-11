"""Find real finney pay drops by script (no hand picking).

A drop: a UID whose stored Incentive fell by more than 30% between two CONSECUTIVE epochs of its subnet, with the same
hotkey at both, Incentive before >= 1000/65535, not the subnet owner's UID, on a single-mechanism Yuma subnet.

How: sample points X every --step blocks over the last --days days. At each X read, for all subnets in one batched
storage read each, Incentive and LastMechansimStepBlock at X and at X + tempo (for every tempo in use). A subnet's
pair counts only when the two LastMechansimStepBlock values are exactly tempo + 1 apart (E1, E2 consecutive). Candidate
UIDs are then checked for hotkey (Keys at both blocks), owner hotkey, mechanism count, epoch consensus and the
commit-reveal flag, again in batched reads. Output: candidates.json (every candidate found, with the scan's read counts)."""
import argparse, json, sys, time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bl_chain as C
from bl_chain import M, _plain, _vec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=10)
    ap.add_argument("--step", type=int, default=2400)
    ap.add_argument("--netuids", default="1-128")
    ap.add_argument("--out", default="candidates.json")
    ap.add_argument("--min-u16", type=int, default=1000)
    ap.add_argument("--drop", type=float, default=0.30)
    a = ap.parse_args()
    t0 = time.time()
    st = C.connect()
    head = int(st.block)
    lo, hi = map(int, a.netuids.split("-"))
    nets = list(range(lo, hi + 1))
    tempos = dict(zip(nets, (int(_plain(t) or 0) for t in C.qb(st, head, M.Tempo, [[n] for n in nets]))))
    tempos = {n: t for n, t in tempos.items() if t > 0}
    nets = sorted(tempos)
    tc = Counter(tempos.values())
    offsets = sorted(set(tc))   # on finney now, consecutive epoch blocks are exactly tempo blocks apart (checked: 360 on SN2)
    C.log(head=head, subnets=len(nets), tempos=dict(tc), offsets=offsets)
    start = head - int(a.days * 7200)
    points = list(range(start, head - min(offsets) - 5, a.step))
    cands, pairs_checked, pairs_ok = [], 0, 0
    for X in points:
        try:
            base_inc = C.qb(st, X, M.Incentive, [[n] for n in nets])
            base_lms = C.qb(st, X, M.LastMechansimStepBlock, [[n] for n in nets])
            found = []
            for d in offsets:
                sub = [n for n in nets if tempos[n] == d]
                if not sub or X + d > head - 2:
                    continue
                inc2 = C.qb(st, X + d, M.Incentive, [[n] for n in sub])
                lms2 = C.qb(st, X + d, M.LastMechansimStepBlock, [[n] for n in sub])
                for n, i2, l2 in zip(sub, inc2, lms2):
                    k = nets.index(n)
                    l1, i1 = int(_plain(base_lms[k]) or 0), _vec(base_inc[k])
                    l2, i2 = int(_plain(l2) or 0), _vec(i2)
                    pairs_checked += 1
                    if l2 - l1 != d or not i1 or not i2:
                        continue
                    pairs_ok += 1
                    for u in range(min(len(i1), len(i2))):
                        if i1[u] >= a.min_u16 and i2[u] <= (1 - a.drop) * i1[u]:
                            found.append({"netuid": n, "uid": u, "E1": l1, "E2": l2, "inc_E1": i1[u], "inc_E2": i2[u],
                                          "rel_drop": round(1 - i2[u] / i1[u], 4), "tempo": tempos[n], "X1": X, "X2": X + d})
            if found:
                # hotkey at both blocks, owner hotkey, mechanism count, epoch consensus, commit-reveal flag at X2
                hk1 = C.qb(st, X, M.Keys, [[c["netuid"], c["uid"]] for c in found])
                by_x2 = {}
                for c, h in zip(found, hk1):
                    c["hotkey_E1"] = str(_plain(h) or "")
                    by_x2.setdefault(c["X2"], []).append(c)
                for X2, cs in by_x2.items():
                    hk2 = C.qb(st, X2, M.Keys, [[c["netuid"], c["uid"]] for c in cs])
                    sn = sorted({c["netuid"] for c in cs})
                    own = dict(zip(sn, C.qb(st, X2, M.SubnetOwnerHotkey, [[n] for n in sn])))
                    mech = dict(zip(sn, C.qb(st, X2, M.MechanismCountCurrent, [[n] for n in sn])))
                    cons = dict(zip(sn, C.qb(st, X2, M.SubnetEpochConsensus, [[n] for n in sn])))
                    cr = dict(zip(sn, C.qb(st, X2, M.CommitRevealWeightsEnabled, [[n] for n in sn])))
                    for c, h in zip(cs, hk2):
                        n = c["netuid"]
                        c["hotkey"] = str(_plain(h) or "")
                        c["owner_hotkey"] = str(_plain(own[n]) or "")
                        c["mechanisms"] = int(_plain(mech[n]) or 1)
                        c["epoch_consensus"] = str(_plain(cons[n]) or "Yuma")
                        c["commit_reveal"] = bool(_plain(cr[n]))
                        c["eligible"] = bool(c["hotkey"] and c["hotkey"] == c["hotkey_E1"] and c["hotkey"] != c["owner_hotkey"]
                                             and c["mechanisms"] == 1 and c["epoch_consensus"] in ("Yuma", "0"))
                        cands.append(c)
            C.log(point=X, found=len(found), eligible_total=sum(c["eligible"] for c in cands), stats=C.STATS, t=round(time.time() - t0))
        except Exception as e:
            C.log(point=X, error=repr(e)[:300])
        Path(a.out).write_text(json.dumps({"head": head, "start": start, "step": a.step, "points": points, "offsets": offsets,
                                           "pairs_checked": pairs_checked, "pairs_consecutive": pairs_ok, "stats": C.STATS,
                                           "t_s": round(time.time() - t0, 1), "candidates": cands}, indent=0))
    print(json.dumps({"candidates": len(cands), "eligible": sum(c["eligible"] for c in cands), "pairs_checked": pairs_checked,
                      "pairs_consecutive": pairs_ok, "stats": C.STATS, "t_s": round(time.time() - t0, 1)}))


if __name__ == "__main__":
    main()
