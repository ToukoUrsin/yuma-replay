"""Replay the latest epoch of every subnet and compare with the chain's stored incentive.

Writes data/epochs/<netuid>.json (inputs, so anyone can re-run offline) and numbers.json.
Usage: python scripts/verify_network.py [netuid ...]
"""
from __future__ import annotations

import dataclasses, json, sys, time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from yumareplay import chain, yuma  # noqa: E402


def fetch_retry(st, netuid, mode):
    for wait in (30, 60, 120, 240, 0):
        try:
            return chain.fetch_epoch_inputs(st, netuid, weights_at=mode)
        except Exception as e:
            if "rate limit" not in str(e).lower() or not wait:
                raise
            print(json.dumps({"netuid": netuid, "rate_limited_wait_s": wait}), flush=True)
            time.sleep(wait)


def main(argv):
    st = chain.connect()
    nets = [int(a) for a in argv] or list(range(1, 129))
    out_dir = ROOT / "data" / "epochs"; out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    import os
    pause = float(os.environ.get("YR_PAUSE", "2"))
    for netuid in nets:
        time.sleep(pause)
        try:
            best = None
            for mode in ("epoch", "before"):
                x = fetch_retry(st, netuid, mode)
                if x is None:
                    break
                r = yuma.run_epoch(x)
                err = yuma.l1(r.incentive, x.chain_incentive)
                if best is None or err < best[0]:
                    best = (err, mode, x, r)
                if err <= 0.01:
                    break
            if best is None:
                continue
            err, mode, x, r = best
            naive = yuma.l1(yuma.naive_incentive(x), x.chain_incentive)
            ci = np.asarray(x.chain_incentive)
            row = dict(netuid=netuid, name=x.meta["name"], block=x.block, n=x.n, consensus=x.meta["epoch_consensus"],
                       yuma=x.meta["yuma_version"], commit_reveal=x.meta["commit_reveal"], weights_at=mode,
                       validators=int((r.stake > 0).sum()), earning=int((ci > 1e-9).sum()),
                       l1=round(err, 5), l1_naive=round(naive, 5))
            (out_dir / f"{netuid}.json").write_text(json.dumps(dataclasses.asdict(x)))
            rows.append(row)
            print(json.dumps(row), flush=True)
        except Exception as e:  # keep going; record the failure
            rows.append(dict(netuid=netuid, error=repr(e)[:200]))
            print(json.dumps(rows[-1]), flush=True)
    name = os.environ.get("YR_OUT") or "verify.jsonl"
    (ROOT / "data" / name).write_text("\n".join(json.dumps(r) for r in rows) + "\n")


if __name__ == "__main__":
    main(sys.argv[1:])
