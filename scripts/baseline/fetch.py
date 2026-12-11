"""Fetch and cache both epochs' inputs for each selected drop (archive, paced). Reruns skip cached files.

usage: python fetch.py selected.json --shard I --nshards K
Writes inputs/<netuid>_<E>.json.gz (EpochInputs incl. the chain's stored Incentive at E) and fetch_<I>.jsonl (timing, reads)."""
import argparse, dataclasses, gzip, json, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bl_chain as C

ap = argparse.ArgumentParser()
ap.add_argument("sel")
ap.add_argument("--shard", type=int, default=0)
ap.add_argument("--nshards", type=int, default=1)
a = ap.parse_args()
sel = json.load(open(a.sel))["selected"]
mine = [c for i, c in enumerate(sel) if i % a.nshards == a.shard]
Path("inputs").mkdir(exist_ok=True)
st = C.connect()
with open(f"fetch_{a.shard}.jsonl", "a") as f:
    for c in mine:
        t0, r0 = time.time(), dict(C.STATS)
        res = {"netuid": c["netuid"], "uid": c["uid"], "E1": c["E1"], "E2": c["E2"]}
        try:
            for E in (c["E1"], c["E2"]):
                p = Path(f"inputs/{c['netuid']}_{E}.json.gz")
                if p.exists():
                    continue
                x = C.lean_epoch_inputs(st, c["netuid"], E)
                with gzip.open(p, "wt") as g:
                    json.dump(dataclasses.asdict(x), g)
            res["ok"] = True
        except Exception as e:
            res["error"] = repr(e)[:300]
        res["t_s"] = round(time.time() - t0, 1)
        res["requests"] = C.STATS["requests"] - r0["requests"]
        res["policy_refusals"] = C.STATS["policy_refusals"] - r0["policy_refusals"]
        res["timeouts"] = C.STATS["timeouts"] - r0["timeouts"]
        f.write(json.dumps(res) + "\n"); f.flush()
        print(json.dumps(res), flush=True)
print(json.dumps({"done": len(mine), "stats": C.STATS}), flush=True)
