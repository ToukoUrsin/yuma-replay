"""Validators whose trust rises most when the miners consensus gives nothing are dropped from their row (bundled epochs)."""
import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
import numpy as np
from yumareplay import yuma, explain
out = []
for f in sorted((ROOT / "data/epochs").glob("*.json")):
    x = yuma.EpochInputs.from_dict(json.loads(f.read_text()))
    if not explain.is_yuma(x):
        continue
    r = yuma.run_epoch(x)
    for v in np.nonzero(r.stake > 0)[0]:
        v = int(v); row = x.weights.get(v) or {}
        vt = float(r.Wc[v].sum())
        if vt > 0.97 or not row:
            continue
        dead = [u for u in row if r.consensus[u] <= 0]
        keep = {u: w for u, w in row.items() if r.consensus[u] > 0}
        if not dead or not keep:
            continue
        y = yuma.EpochInputs(**{**x.__dict__, "weights": {**x.weights, v: keep}})
        r2 = yuma.run_epoch(y)
        out.append({"netuid": x.netuid, "uid": v, "block": x.block, "stake": round(float(r.stake[v]), 4), "vt": round(vt, 4),
                    "vt_after": round(float(r2.Wc[v].sum()), 4), "dead": len(dead), "row": len(row),
                    "dead_share": round(sum(row[u] for u in dead) / sum(row.values()), 4)})
out.sort(key=lambda o: -(o["vt_after"] - o["vt"]))
for o in out[:25]:
    print(json.dumps(o))
print("total", len(out))
