"""Record the epochs before the snapshot epoch for each subnet: data/history/<netuid>.json.gz (oldest first).

Usage: python scripts/record_history.py [--epochs 7] [netuid ...]
Reads data/epochs/<netuid>.json for the snapshot epoch block, then walks back one epoch at a time.
"""
from __future__ import annotations

import argparse, dataclasses, gzip, json, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from yumareplay import chain, yuma  # noqa: E402


def fetch(st, netuid, before):
    for wait in (20, 40, 80, 160, 300, 300, 0):
        try:
            return chain.fetch_epoch_inputs(st, netuid, before_block=before)
        except Exception as e:
            if not wait:
                raise
            print(json.dumps({"netuid": netuid, "before": before, "retry_in_s": wait, "error": repr(e)[:120]}), flush=True)
            time.sleep(wait)
            st = chain.connect()
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=7)
    ap.add_argument("netuid", type=int, nargs="*")
    a = ap.parse_args()
    out = ROOT / "data" / "history"; out.mkdir(parents=True, exist_ok=True)
    st = chain.connect()
    nets = a.netuid or sorted(int(p.stem) for p in (ROOT / "data" / "epochs").glob("*.json"))
    for n in nets:
        f = ROOT / "data" / "epochs" / f"{n}.json"
        if not f.exists():
            continue
        cur = yuma.EpochInputs.from_dict(json.loads(f.read_text()))
        eps, before = [], cur.block - 1
        try:
            for _ in range(a.epochs):
                x = fetch(st, n, before)
                if x is None or x.block >= before + 1 or x.block <= 0:
                    break
                eps.append(dataclasses.asdict(x))
                before = x.block - 1
        except Exception as e:
            print(json.dumps({"netuid": n, "error": repr(e)[:200], "got": len(eps)}), flush=True)
        eps.reverse()
        with gzip.open(out / f"{n}.json.gz", "wt") as g:
            json.dump(eps, g)
        print(json.dumps({"netuid": n, "epochs": len(eps), "blocks": [e["block"] for e in eps]}), flush=True)


if __name__ == "__main__":
    main()
