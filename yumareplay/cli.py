"""yumareplay CLI.

  yumareplay explain NETUID UID       why this UID earned what it earned in the last epoch
  yumareplay whatif NETUID UID --validator V --weight 0.2
  yumareplay check NETUID [...]       replay vs chain incentive (L1 distance); exits 1 on a mismatch
"""
from __future__ import annotations

import argparse, json, sys

from . import chain, explain, yuma


def _inputs(netuid: int, network: str | None, offline: str | None):
    if offline:
        return yuma.EpochInputs.from_dict(json.load(open(offline)))
    x = chain.fetch_epoch_inputs(chain.connect(network), netuid)
    if x is None:
        sys.exit(f"subnet {netuid} not found on {network or chain.DEFAULT_NETWORK}")
    return x


def _uid(x, who: str) -> int:
    if who.lstrip("-").isdigit():
        return int(who)
    hks = x.meta.get("hotkeys") or []
    if who in hks:
        return hks.index(who)
    sys.exit(f"hotkey {who} is not registered on subnet {x.netuid}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="yumareplay", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--network", help="finney (default), test, local, or a ws(s):// endpoint")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--offline", metavar="FILE", help="replay saved epoch inputs instead of reading the chain")
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("explain"); e.add_argument("netuid", type=int); e.add_argument("uid", help="UID or hotkey")
    w = sub.add_parser("whatif"); w.add_argument("netuid", type=int); w.add_argument("uid")
    w.add_argument("--validator", type=int); w.add_argument("--weight", type=float); w.add_argument("--kappa", type=float); w.add_argument("--drop", type=int)
    c = sub.add_parser("check"); c.add_argument("netuid", type=int, nargs="+")
    c.add_argument("--max-l1", type=float, default=0.01, help="L1 distance that still counts as a match (default 0.01)")
    a = p.parse_args(argv)

    if a.cmd == "check":
        st = None if a.offline else chain.connect(a.network)
        bad = 0
        for n in a.netuid:
            x = yuma.EpochInputs.from_dict(json.load(open(a.offline))) if a.offline else chain.fetch_epoch_inputs(st, n)
            if x is None:
                print(f"SN{n}: not found"); bad += 1; continue
            r = yuma.run_epoch(x)
            d = yuma.l1(r.incentive, x.chain_incentive)
            bad += d > a.max_l1
            print(json.dumps({"netuid": n, "block": x.block, "l1": round(d, 6), "match": d <= a.max_l1}) if a.json
                  else f"SN{n} epoch {x.block}: replay vs chain L1 = {d:.6f} ({'match' if d <= a.max_l1 else 'MISMATCH'})")
        sys.exit(1 if bad else 0)   # non-zero exit lets CI fail on a mismatch
    x = _inputs(a.netuid, a.network, a.offline)
    uid = _uid(x, a.uid)
    if a.cmd == "explain":
        out = explain.explain_uid(x, uid)
        if a.json:
            print(json.dumps(out, indent=2)); return
        if not out["ok"]:
            sys.exit(out["error"])
        print(f"SN{x.netuid} {x.meta.get('name','')} - epoch at block {x.block} - UID {uid}")
        print(f"incentive {out['incentive']*100:.3f}%  (chain: {out['chain_incentive']*100:.3f}%)" if out["chain_incentive"] is not None else "")
        for line in out["reasons"]:
            print(" -", line)
        print("\n  validator   stake   weight  clipped-to  contribution")
        for row in out["validators"]:
            print(f"  {row['uid']:>9}  {row['stake_share']*100:5.1f}%  {row['weight']:.4f}  {row['clipped']:.4f}      {row['contribution']:.5f}{'  (outdated)' if row['outdated'] else ''}")
    else:
        try:
            out = explain.what_if(x, uid, validator=a.validator, weight=a.weight, kappa=a.kappa, drop_validator=a.drop)
        except ValueError as err:
            sys.exit(str(err))
        print(json.dumps(out, indent=2) if a.json else f"UID {uid}: {out['before']*100:.3f}% -> {out['after']*100:.3f}%")


if __name__ == "__main__":
    main()
