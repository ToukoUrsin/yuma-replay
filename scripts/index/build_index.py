"""Pay index for the hosted Yuma Debugger: every subnet's stored Incentive at every epoch of the last N days.

Two modes, both read-only against the public archive (batched storage reads, paced, rate-limit aware):
  points --start B --end B --step S --out shard.json.gz
      At every S-th block X in [start, end): for all subnets in one batched read each, LastMechansimStepBlock and
      Incentive at X. Each distinct LastMechansimStepBlock is one epoch of that subnet; Incentive read at X is the
      vector that epoch stored (nothing else writes it between epochs).
  head --out head.json.gz
      At the finalized head: subnets (NetworksAdded), Tempo, owner hotkey, mechanism count, epoch consensus,
      commit-reveal flag, and for every UID its hotkey and BlockAtRegistration (to tell a drop from a UID changing hands).
merge.py (same folder) turns the shards + head into the bundled data/index/ files and the drops list."""
from __future__ import annotations

import argparse, gzip, json, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "baseline"))
import bl_chain as C  # noqa: E402
from bl_chain import M, _plain, _vec  # noqa: E402

NETS = list(range(1, 257))


def subnets(st, block):
    added = C.qb(st, block, M.NetworksAdded, [[n] for n in NETS])
    return [n for n, a in zip(NETS, added) if bool(_plain(a))]


def points(a):
    st = C.connect()
    t0 = time.time()
    nets = subnets(st, a.end)
    # Sample each subnet at least once per epoch interval (tempo + 1 blocks): a subnet whose tempo is below --step
    # (SN1: tempo 99) gets its own denser grid, read only for it; the rest share the --step grid.
    tempo = {n: int(_plain(v) or 360) for n, v in zip(nets, C.qb(st, a.end, M.Tempo, [[n] for n in nets]))}
    due: dict[int, list[int]] = {}
    for n in nets:
        if a.dense_only and tempo[n] >= a.step:  # backfill: only the subnets the shared grid under-samples
            continue
        for X in range(a.start, a.end, max(1, min(a.step, tempo[n]))):
            due.setdefault(X, []).append(n)
    out = {"nets": nets, "step": a.step, "tempo": tempo, "start": a.start, "end": a.end, "points": []}
    for X in sorted(due):
        ns = due[X]
        try:
            lms = C.qb(st, X, M.LastMechansimStepBlock, [[n] for n in ns])
            inc = C.qb(st, X, M.Incentive, [[n] for n in ns])
        except Exception as e:  # noqa: BLE001
            C.log(point=X, error=repr(e)[:300])
            out["points"].append({"X": X, "error": repr(e)[:200]})
            continue
        row = {}
        for n, l, i in zip(ns, lms, inc):
            l = int(_plain(l) or 0)
            if l:
                row[str(n)] = [l, _vec(i) or []]
        out["points"].append({"X": X, "s": row})
        if len(out["points"]) % 20 == 0:
            C.log(point=X, done=len(out["points"]), stats=C.STATS, t=round(time.time() - t0))
    out["stats"], out["t_s"] = dict(C.STATS), round(time.time() - t0, 1)
    with gzip.open(a.out, "wt") as f:
        json.dump(out, f)
    print(json.dumps({"out": a.out, "points": len(out["points"]), "stats": C.STATS, "t_s": out["t_s"]}))


def head(a):
    # The head snapshot is recent state: a plain finney node serves it without the archive's historical budget.
    st = C.bt.Subtensor(a.network) if a.network else C.connect()
    t0 = time.time()
    h = int(st.finalized_block if hasattr(st, "finalized_block") else st.block)
    h = a.block or h
    nets = subnets(st, h)
    one = lambda item: dict(zip(nets, (_plain(v) for v in C.qb(st, h, item, [[n] for n in nets]))))
    info = {"head": h, "nets": nets, "tempo": one(M.Tempo), "owner_hotkey": one(M.SubnetOwnerHotkey),
            "mechanisms": one(M.MechanismCountCurrent), "consensus": one(M.SubnetEpochConsensus),
            "commit_reveal": one(M.CommitRevealWeightsEnabled), "n": one(M.SubnetworkN), "hotkeys": {}, "reg": {}}
    for n in nets:
        k = int(info["n"][n] or 0)
        if not k:
            continue
        ps = [[n, u] for u in range(k)]
        info["hotkeys"][n] = [str(_plain(v) or "") for v in C.qb(st, h, M.Keys, ps)]
        info["reg"][n] = [int(_plain(v) or 0) for v in C.qb(st, h, M.BlockAtRegistration, ps)]
    info = json.loads(json.dumps(info, default=str))
    info["stats"], info["t_s"] = dict(C.STATS), round(time.time() - t0, 1)
    with gzip.open(a.out, "wt") as f:
        json.dump(info, f)
    print(json.dumps({"out": a.out, "head": h, "subnets": len(nets), "stats": C.STATS, "t_s": info["t_s"]}))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="mode", required=True)
    p = sub.add_parser("points"); p.add_argument("--start", type=int, required=True); p.add_argument("--end", type=int, required=True)
    p.add_argument("--step", type=int, default=180); p.add_argument("--out", required=True)
    p.add_argument("--dense-only", action="store_true", help="read only subnets with tempo < step (backfill older shards)")
    h = sub.add_parser("head"); h.add_argument("--block", type=int); h.add_argument("--network", default=""); h.add_argument("--out", required=True)
    a = ap.parse_args()
    points(a) if a.mode == "points" else head(a)


if __name__ == "__main__":
    main()
