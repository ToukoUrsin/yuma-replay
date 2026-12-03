"""Build numbers.json (every number the site shows) from data/verify.jsonl + data/epochs."""
from __future__ import annotations

import json, statistics, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from yumareplay import explain, yuma  # noqa: E402

THRESH = 0.01
STRICT = 0.001


def main():
    # recompute every replay from the recorded chain inputs, so this file is reproducible offline
    rows = []
    for f in sorted((ROOT / "data" / "epochs").glob("*.json"), key=lambda p: int(p.stem)):
        x = yuma.EpochInputs.from_dict(json.loads(f.read_text()))
        res = yuma.run_epoch(x)
        ci = [c for c in x.chain_incentive]
        rows.append(dict(netuid=x.netuid, name=x.meta.get("name", ""), block=x.block, n=x.n,
                         consensus=x.meta.get("epoch_consensus"), yuma=x.meta.get("yuma_version"),
                         commit_reveal=x.meta.get("commit_reveal"), validators=int((res.stake > 0).sum()),
                         earning=sum(1 for c in ci if c > 1e-9), l1=round(yuma.l1(res.incentive, ci), 6),
                         l1_naive=round(yuma.l1(yuma.naive_incentive(x), ci), 6)))
    (ROOT / "data" / "verify.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    ok = rows
    ym = [r for r in ok if r.get("consensus") == 0]
    nul = [r for r in ok if r.get("consensus") == 1]
    matched = [r for r in ym if r["l1"] <= THRESH]
    naive = [r for r in ym if r["l1_naive"] <= THRESH]
    spread = [r for r in ym if r["earning"] > 1]
    # the example the site opens on: a miner that validators scored but consensus zeroed
    example, best = None, -1.0
    for r in matched:
        x = yuma.EpochInputs.from_dict(json.loads((ROOT / "data" / "epochs" / f"{r['netuid']}.json").read_text()))
        res = yuma.run_epoch(x)
        for u in range(x.n):
            if u == x.owner_uid or res.stake[u] > 0 or res.incentive[u] > 1e-9:
                continue
            backers = [v for v in range(x.n) if res.stake[v] > 0 and res.W[v, u] > 0]
            backing = float(sum(res.stake[v] for v in backers))
            top_weight = max((float(res.W[v, u]) for v in backers), default=0.0)
            # scored for real (some validator gave it >= 1% of its weights) yet zeroed by consensus
            if 0.1 < backing < x.kappa and top_weight >= 0.01 and backing > best and r["earning"] > 3:
                best, example = backing, {"netuid": r["netuid"], "uid": u}
    blocks = [r["block"] for r in ok]
    out = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": "data/epochs/*.json recorded from Bittensor finney by scripts/verify_network.py; recomputed by scripts/make_numbers.py",
        "network": {
            "subnets_read": len(ok),
            "checked": len(ym), "null_consensus": len(nul), "threshold": THRESH,
            "matched": len(matched), "naive_matched": len(naive),
            "spread_checked": len(spread), "spread_matched": sum(1 for r in spread if r["l1"] <= THRESH),
            "spread_naive_matched": sum(1 for r in spread if r["l1_naive"] <= THRESH),
            "median_l1": round(statistics.median(r["l1"] for r in ym), 6) if ym else None,
            "median_l1_naive": round(statistics.median(r["l1_naive"] for r in ym), 6) if ym else None,
            "one_uid_subnets": sum(1 for r in ym if r["earning"] == 1),
            "block_min": min(blocks) if blocks else 0, "block_max": max(blocks) if blocks else 0,
            "mismatched": [r["netuid"] for r in ym if r["l1"] > THRESH],
            "max_l1": round(max(r["l1"] for r in ym), 4) if ym else None,
            "strict_threshold": STRICT,
            "strict_matched": sum(1 for r in ym if r["l1"] <= STRICT),
            "strict_naive_matched": sum(1 for r in ym if r["l1_naive"] <= STRICT),
            "spread_strict_matched": sum(1 for r in spread if r["l1"] <= STRICT),
            "spread_strict_naive_matched": sum(1 for r in spread if r["l1_naive"] <= STRICT),
        },
        "example": example or {"netuid": ok[0]["netuid"], "uid": 0},
    }
    (ROOT / "numbers.json").write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
