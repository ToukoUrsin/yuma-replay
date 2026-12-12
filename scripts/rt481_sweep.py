"""Runtime 481 miner shortfall: funded vs paid miner emission at every epoch runtime 481 ran, on the subnets whose
emission split between mechanisms / validators was uneven (data/proof/rt481/splits.json), read from the public archive.

For each subnet and each epoch block E with spec 481 live (native/spec_tags.json: blocks 9,319,004..9,334,380):
  miner_funded     PendingServerEmission at E-1 plus one block's increment (read at E+1: the epoch drains it to 0 at E
                   and block E+1 adds one block), the budget subtensor's epoch hands to miners (as yumareplay/native.py)
  val_root_funded  the same for PendingValidatorEmission + PendingRootAlphaDivs
  miner_paid       the sum of the IncentiveAlphaEmittedToMiners event at E (what miners were credited)
  per_uid_paid     that event's per-UID amounts
scripts/numbers.py (rt481) sums miner_funded - miner_paid over every epoch: rt481.underpaid_alpha in numbers.json.

  python scripts/rt481_sweep.py --out data/proof/rt481/sweep.json [--check data/proof/rt481/sweep.json]
Read-only; about 8 archive reads per epoch, one thread per subnet."""
from __future__ import annotations

import argparse, json, sys, tempfile, threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# scripts/numbers.py would shadow the standard library's numbers module (fractions imports it): drop this directory
sys.path = [p for p in sys.path if Path(p or ".").resolve() != Path(__file__).resolve().parent]
sys.path.insert(0, str(ROOT))
import fractions  # noqa: E402,F401 - before the worker threads import it
NETS = [16, 35, 36, 41, 47, 59, 70, 122]


def spec_range(spec: int = 481) -> tuple[int, int]:
    r = next(r for r in json.loads((ROOT / "native" / "spec_tags.json").read_text())["ranges"] if r["spec"] == spec)
    return r["first_block"], r["last_block"]


def miner_event(arch, netuid: int, E: int) -> list[int] | None:
    from bittensor._generated import storage as S

    def read():
        for e in arch.st.at(E).query(S.System.Events, []) or []:
            if e.get("module_id") != "SubtensorModule" or e.get("event_id") != "IncentiveAlphaEmittedToMiners":
                continue
            a = e.get("attributes")
            idx = int(a["netuid"]) if isinstance(a, dict) else int(a[0])
            if idx == netuid:   # mechanism 0 of a single-mechanism subnet: the index is the netuid
                em = a["emissions"] if isinstance(a, dict) else a[1]
                return [int(z) for z in em]
        return None
    return arch.cached(f"minerev|{netuid}|{E}", read)


def sweep_subnet(netuid: int, first: int, last: int, cache: Path, out: list, lock):
    from yumareplay.whydata import Archive
    arch = Archive(root=cache / str(netuid))
    p = lambda item, b: int(arch.storage(item, [netuid], b) or 0)
    E = arch.last_epoch(netuid, last)
    rows = []
    while E >= first:
        prevE = arch.last_epoch(netuid, E - 1)
        fund = lambda item: p(item, E - 1) + p(item, E + 1)
        paid = miner_event(arch, netuid, E)
        rows.append({"netuid": netuid, "E": E, "prevE": prevE, "miner_funded": fund("PendingServerEmission"),
                     "val_root_funded": fund("PendingValidatorEmission") + fund("PendingRootAlphaDivs"),
                     "miner_paid": sum(paid) if paid is not None else None, "per_uid_paid": paid})
        print(json.dumps({"netuid": netuid, "E": E, "funded_minus_paid": rows[-1]["miner_funded"] - (rows[-1]["miner_paid"] or 0)}), flush=True)
        E = prevE
    with lock:
        out.extend(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--check", help="an earlier sweep.json to compare with, row by row")
    ap.add_argument("--netuids", default=",".join(map(str, NETS)))
    a = ap.parse_args()
    first, last = spec_range()
    cache = Path(tempfile.mkdtemp(prefix="rt481-"))
    out, lock = [], threading.Lock()
    ts = [threading.Thread(target=sweep_subnet, args=(int(n), first, last, cache, out, lock)) for n in a.netuids.split(",")]
    for t in ts: t.start()
    for t in ts: t.join()
    out.sort(key=lambda r: (r["netuid"], -r["E"]))
    Path(a.out).write_text(json.dumps(out))
    under = sum(max(0, r["miner_funded"] - r["miner_paid"]) for r in out if r["miner_paid"])
    print(json.dumps({"epochs": len(out), "underpaid_rao": under, "underpaid_alpha": round(under / 1e9, 1)}))
    if a.check:
        old = {(r["netuid"], r["E"]): r for r in json.loads(Path(a.check).read_text())}
        new = {(r["netuid"], r["E"]): r for r in out}
        same = sum(1 for k in new if k in old and all(old[k].get(f) == new[k].get(f) for f in ("miner_funded", "miner_paid", "val_root_funded")))
        print(json.dumps({"check": a.check, "rows_old": len(old), "rows_new": len(new), "rows_equal": same,
                          "missing": sorted(set(old) - set(new))[:10], "extra": sorted(set(new) - set(old))[:10]}))


if __name__ == "__main__":
    main()
