"""Record what the bonds and dividends step of each saved epoch needs, read from the chain.

For every data/epochs/<netuid>.json (epoch block E) this saves data/bonds/<netuid>.json.gz with
the bond matrix as stored one block before the epoch (the previous epoch's EMA bonds), the
hyperparameters the bonds step reads, and what the chain stored at E: dividends, consensus and
emission per UID. Read-only; usage: python scripts/record_bonds.py [netuid ...]
"""
from __future__ import annotations

import gzip
import json
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from yumareplay import chain  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "bonds"


def record(st, netuid: int) -> dict:
    x = json.loads((ROOT / "data" / "epochs" / f"{netuid}.json").read_text())
    return chain.fetch_bond_inputs(st, netuid, int(x["block"]))


def main(argv: list[str]) -> int:
    nets = [int(a) for a in argv] or sorted(int(p.stem) for p in (ROOT / "data" / "epochs").glob("*.json"))
    OUT.mkdir(parents=True, exist_ok=True)
    st = chain.connect()
    bad = 0
    for net in nets:
        for wait in (10, 30, 60, 120, 240, 0):
            try:
                d = record(st, net)
                with gzip.open(OUT / f"{net}.json.gz", "wt") as f:
                    json.dump(d, f, separators=(",", ":"))
                print(net, "ok", len(d["mechanisms"]), "mechanisms", flush=True)
                break
            except Exception as e:  # rate limits on historical reads: back off and retry
                print(net, "retry" if wait else "FAILED", repr(e)[:300], flush=True)
                if not wait:
                    bad += 1
                time.sleep(wait)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
