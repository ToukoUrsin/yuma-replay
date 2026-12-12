"""yumareplay CLI.

  yuma replay explain NETUID UID       why this UID earned what it earned in the last epoch
  yuma replay history NETUID UID       the same UID across recorded epochs (bundled data only)
  yuma replay whatif NETUID UID --validator V --weight 0.2 | --kappa 0.6 | --drop V
  yuma replay preflight NETUID VALIDATOR --weights '{"12": 0.6, "40": 0.4}' [--max-drop 0.05] [--min-vtrust 0.9]
                                      what new weights will do at the next epoch, before you send them;
                                      exits 1 if a threshold fails (--weights current: your row as it stands)
  yuma replay watch NETUID VALIDATOR [--min-vtrust 0.9] [--webhook URL]
                                      every epoch, pre-flight the validator's row as it stands; alert (print, and
                                      POST the report to URL) when a threshold fails. --once: one check, exit 1 on alert
  yuma replay check NETUID [...]       replay vs what the chain stored (incentive, dividends, consensus);
                                      exits 1 if any UID differs by more than --max-units (default 0),
                                      2 if a subnet could not be read (after backing off on rate limits)

Without --offline every command reads the chain (finney by default).
"""
from __future__ import annotations

import argparse, json, re, sys, time
from pathlib import Path

from . import bonds, explain, yuma


def _load(path: str, netuid: int):
    try:
        with open(path) as f:
            x = yuma.EpochInputs.from_dict(json.load(f))
    except FileNotFoundError:
        sys.exit(f"error: no such file: {path}")
    except (ValueError, KeyError, TypeError) as e:
        sys.exit(f"error: {path} is not a saved epoch ({type(e).__name__}: {e})")
    if x.netuid != netuid:
        sys.exit(f"error: {path} holds subnet {x.netuid}, not subnet {netuid}")
    return x


def _connect(network):
    from . import chain
    try:
        return chain.connect(network)
    except Exception as e:
        sys.exit(f"error: could not reach {network or chain.DEFAULT_NETWORK}: {type(e).__name__}: {e}")


def _fetch(st, netuid, network):
    from . import chain
    try:
        x = chain.fetch_epoch_inputs(st, netuid)
    except Exception as e:
        sys.exit(f"error: reading subnet {netuid} failed: {type(e).__name__}: {e}")
    if x is None:
        sys.exit(f"error: subnet {netuid} not found on {network or chain.DEFAULT_NETWORK}")
    return x


def _inputs(netuid: int, network: str | None, offline: str | None):
    """The epoch plus its bond inputs: from the chain, or with --offline from FILE and data/bonds/N.json.gz beside it."""
    if offline:
        x = _load(offline, netuid)
        f = Path(offline).resolve().parent.parent / "bonds" / f"{netuid}.json.gz"
        b = bonds.BondInputs.load(f) if f.exists() else None
        return x, (b if b is not None and b.block == x.block else None)
    st = _connect(network)
    x = _fetch(st, netuid, network)
    from . import chain
    try:
        b = chain.fetch_bonds(st, netuid, x.block) if explain.is_yuma(x) else None
    except Exception as e:
        print(f"note: could not read bonds for subnet {netuid} ({type(e).__name__}); dividends are left out", file=sys.stderr)
        b = None
    return x, b


def _read_retry(st, netuid: int, waits=(10, 30, 60, 120)):
    """One subnet's epoch and bonds from the chain, backing off when the public endpoint rate-limits us."""
    from . import chain
    err = None
    for wait in (*waits, None):
        try:
            x = chain.fetch_epoch_inputs(st, netuid)
            b = chain.fetch_bonds(st, netuid, x.block) if x is not None and explain.is_yuma(x) else None
            return x, b, None
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
            if wait is None or "rate limit" not in str(e).lower():
                break
            print(f"SN{netuid}: rate-limited, retrying in {wait} s", file=sys.stderr)
            time.sleep(wait)
    return None, None, err


def _uid(x, who: str) -> int:
    if who.lstrip("-").isdigit():
        u = int(who)
        if not 0 <= u < x.n:
            sys.exit(f"error: UID {u} is not registered on subnet {x.netuid} (it has UIDs 0-{x.n - 1})")
        return u
    if not re.fullmatch(r"5[1-9A-HJ-NP-Za-km-z]{40,60}", who):
        sys.exit(f"error: {who!r} is neither a UID (a whole number) nor an SS58 hotkey")
    hks = x.meta.get("hotkeys") or []
    if who in hks:
        return hks.index(who)
    sys.exit(f"error: hotkey {who} is not registered on subnet {x.netuid}")


def _pct(v):
    return "-" if v is None else f"{v*100:.3f}%"


def main(argv=None):
    p = argparse.ArgumentParser(prog="yuma replay", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--network", help="finney (default), test, local, or a ws(s):// endpoint")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--offline", metavar="FILE", help="replay a saved epoch (data/epochs/N.json) instead of reading the chain")
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("explain"); e.add_argument("netuid", type=int); e.add_argument("uid", help="UID or hotkey")
    h = sub.add_parser("history"); h.add_argument("netuid", type=int); h.add_argument("uid", help="UID or hotkey")
    w = sub.add_parser("whatif"); w.add_argument("netuid", type=int); w.add_argument("uid")
    w.add_argument("--validator", type=int, help="validator UID whose weight to change")
    w.add_argument("--weight", type=float, help="new weight for UID in that validator's row, 0..1")
    w.add_argument("--kappa", type=float, help="consensus threshold, 0..1")
    w.add_argument("--drop", type=int, help="validator UID to remove")
    f = sub.add_parser("preflight"); f.add_argument("netuid", type=int); f.add_argument("validator", help="validator UID or hotkey")
    f.add_argument("--weights", default="current", help='new row: 162:0.7,72:0.3, JSON {"162": 0.7}, @file.json, or "current" (default)')
    f.add_argument("--min-vtrust", type=float, help="fail if validator trust after the change is below this (0..1)")
    f.add_argument("--max-drop", type=float, help="fail if validator trust falls by more than this")
    f.add_argument("--max-clipped", type=float, help="fail if more than this share of the row is clipped away (0..1)")
    wa = sub.add_parser("watch"); wa.add_argument("netuid", type=int); wa.add_argument("validator", help="validator UID or hotkey")
    wa.add_argument("--min-vtrust", type=float); wa.add_argument("--max-drop", type=float); wa.add_argument("--max-clipped", type=float)
    wa.add_argument("--webhook", help="POST the JSON report here on every alert (Slack, Discord or any HTTP endpoint)")
    wa.add_argument("--every", type=int, default=120, help="seconds between chain reads (default 120)")
    wa.add_argument("--once", action="store_true", help="check once and exit: 0 ok, 1 alert")
    c = sub.add_parser("check"); c.add_argument("netuid", type=int, nargs="+")
    c.add_argument("--max-units", type=int, default=0,
                   help="largest per-UID difference, in 1/65535 units, that still passes (default 0: bit-exact)")
    a = p.parse_args(argv)

    if a.cmd == "check":
        if a.offline and len(a.netuid) > 1:
            sys.exit("error: --offline replays one file, so check takes one netuid with it")
        bad = unread = 0
        st = None if a.offline else _connect(a.network)
        for n in a.netuid:
            if a.offline:
                x, b = _inputs(n, a.network, a.offline)
            else:
                x, b, err = _read_retry(st, n)
                if err:
                    unread += 1
                    print(f"SN{n}: not checked, the chain did not answer ({err})"); continue
                if x is None:
                    unread += 1
                    print(f"SN{n}: not found on {a.network or 'finney'}; not checked"); continue
            if not explain.is_yuma(x):
                print(f"SN{n}: runs the Null consensus, not Yuma; skipped"); continue
            r = yuma.run_epoch(x)
            q, c = r.incentive_u16, yuma.chain_u16(x)
            res = {"netuid": n, "block": x.block, "uids": x.n, "incentive_differ": int((q != c).sum()),
                   "incentive_max_units": int(abs(q - c).max()) if x.n else 0}
            if b is not None:
                s = bonds.replay(x, b)
                cd, cc = bonds.chain_vec(b.chain_dividends_u16, x.n), bonds.chain_vec(b.chain_consensus_u16, x.n)
                res.update(dividends_differ=int((s.dividends_u16 != cd).sum()), dividends_max_units=int(abs(s.dividends_u16 - cd).max()),
                           consensus_differ=int((s.consensus_u16 != cc).sum()), consensus_max_units=int(abs(s.consensus_u16 - cc).max()),
                           mechanisms=len(s.mechanisms))
            worst = max(v for k, v in res.items() if k.endswith("max_units"))
            res["pass"] = worst <= a.max_units
            bad += not res["pass"]
            if a.json:
                print(json.dumps(res)); continue
            parts = [f"incentive {x.n - res['incentive_differ']}/{x.n}"]
            if b is not None:
                parts += [f"dividends {x.n - res['dividends_differ']}/{x.n}", f"consensus {x.n - res['consensus_differ']}/{x.n}"]
            tail = "" if b is not None else " (no bond data: dividends not checked)"
            verdict = "PASS" if res["pass"] else f"FAIL (largest difference {worst} of 65535)"
            print(f"SN{n} epoch {x.block}: UIDs bit-exact with the chain: {', '.join(parts)}{tail} - {verdict}")
        if len(a.netuid) > 1 and not a.json:
            print(f"{len(a.netuid) - bad - unread} passed, {bad} failed, {unread} not checked")
        sys.exit(1 if bad else 2 if unread else 0)   # non-zero exit lets CI fail on any mismatch

    if a.cmd == "preflight":
        return _preflight(a)
    if a.cmd == "watch":
        return _watch(a)

    if a.cmd == "history":
        from .store import Store
        s = Store()
        x = s.get(a.netuid)
        if x is None:
            sys.exit(f"error: subnet {a.netuid} is not in the bundled data")
        uid = _uid(x, a.uid)
        out = explain.history(s.history(a.netuid), uid)
        if a.json:
            print(json.dumps(out, indent=2)); return
        print(f"SN{a.netuid} UID {uid}: {len(out['epochs'])} recorded epochs, oldest first")
        for ep in out["epochs"]:
            if ep["code"] == "other_hotkey":
                print(f"  {ep['block']:>9}  another hotkey held this UID"); continue
            print(f"  {ep['block']:>9}  replay {_pct(ep['incentive']):>9}  chain {_pct(ep['chain']):>9}  {'exact' if ep['exact'] else 'DIFFERS'}  {ep['code']}")
        ch = out["change"]
        if ch:
            print(f"Biggest change {ch['from_block']} -> {ch['to_block']}: validator {ch['validator']} weight to this UID "
                  f"{ch['weight_from']*100:.2f}% -> {ch['weight_to']*100:.2f}% (stake {ch['stake_from']*100:.1f}% -> {ch['stake_to']*100:.1f}%)")
        return

    x, b = _inputs(a.netuid, a.network, a.offline)
    uid = _uid(x, a.uid)
    if a.cmd == "explain":
        out = explain.explain_uid(x, uid, b)
        if a.json:
            print(json.dumps(out, indent=2)); return
        if not out["ok"]:
            sys.exit(out["error"])
        print(f"SN{x.netuid} {x.meta.get('name','')} - epoch at block {x.block} - UID {uid}")
        if out["chain_incentive"] is not None:
            same = "bit-exact" if out["incentive_u16"] == out["chain_u16"] else f"differs by {abs(out['incentive_u16'] - out['chain_u16'])} u16 units"
            print(f"incentive {out['incentive']*100:.3f}%  (chain stored {out['chain_incentive']*100:.3f}%, {same})")
        for line in out["reasons"]:
            print(" -", line)
        if out["is_validator"] and out["own_weights"]:
            print("\n  miner     its weight  consensus  kept")
            for row in out["own_weights"]:
                print(f"  {row['uid']:>5}  {row['weight']*100:9.2f}%  {row['consensus']*100:8.2f}%  {row['kept']*100:6.2f}%")
        if out["is_validator"]:
            return
        print("\n  validator   stake   weight  clipped-to  contribution")
        for row in out["validators"]:
            print(f"  {row['uid']:>9}  {row['stake_share']*100:5.1f}%  {row['weight']:.4f}  {row['clipped']:.4f}      {row['contribution']:.5f}{'  (outdated)' if row['outdated'] else ''}")
    else:
        if not explain.is_yuma(x):
            sys.exit(f"error: subnet {x.netuid} runs the Null consensus, not Yuma")
        if (a.validator is None) != (a.weight is None):
            sys.exit("error: --validator and --weight go together")
        try:
            out = explain.what_if(x, uid, validator=a.validator, weight=a.weight, kappa=a.kappa, drop_validator=a.drop, b=b)
        except ValueError as err:
            sys.exit(f"error: {err}")
        if a.json:
            print(json.dumps(out, indent=2)); return
        line = f"UID {uid}: {out['before']*100:.3f}% -> {out['after']*100:.3f}% of miner incentive"
        if "alpha_after" in out:
            line += f" ({out['alpha_before']:,.2f} -> {out['alpha_after']:,.2f} α per epoch, about {out['alpha_per_day_after']:,.0f} α a day)"
        print(line)


def _row(spec: str):
    from .preflight import parse_row
    if spec.startswith("@"):
        try:
            spec = open(spec[1:]).read()
        except OSError as e:
            sys.exit(f"error: cannot read {spec[1:]}: {e}")
    try:
        return parse_row(spec)
    except ValueError as e:
        sys.exit(f"error: {e}")


def _preflight(a):
    from . import preflight as pf
    info = None
    if a.offline:
        x, b = _inputs(a.netuid, a.network, a.offline)
    else:
        from . import chain
        st = _connect(a.network)
        try:
            x, bd, info = chain.fetch_current_inputs(st, a.netuid)
        except Exception as e:
            sys.exit(f"error: reading subnet {a.netuid} failed: {type(e).__name__}: {e}")
        if x is None:
            sys.exit(f"error: subnet {a.netuid} not found on {a.network or chain.DEFAULT_NETWORK}")
        b = bonds.BondInputs.from_dict(bd)
    if not explain.is_yuma(x):
        sys.exit(f"error: subnet {x.netuid} runs the Null consensus, not Yuma")
    v = _uid(x, a.validator)
    try:
        out = pf.preflight(x, b, v, _row(a.weights), min_vtrust=a.min_vtrust, max_drop=a.max_drop, max_clipped=a.max_clipped)
    except ValueError as err:
        sys.exit(f"error: {err}")
    if info:
        out.update(blocks_left=info["blocks_left"], read_at_block=info["head"])
    if a.json:
        print(json.dumps(out, indent=2))
    else:
        when = f"next epoch at block {out['epoch_block']:,}" + (f" (~{info['blocks_left'] * 12 // 60} min)" if info else " (replaying a saved epoch)")
        if out["commit_reveal"] and info:
            when += f"; a row committed now is used near block {out['applies_at_block']:,}"
        print(f"SN{x.netuid} validator UID {v} - {when}")
        print(f"validator trust {out['vtrust_before']:.4f} -> {out['vtrust_after']:.4f}   clipped away {out['clipped_share']*100:.2f}% of the row")
        if out["dividends_after"] is not None:
            d = f"dividends share {out['dividends_before']*100:.3f}% -> {out['dividends_after']*100:.3f}% of the validator pool"
            if "alpha_after" in out:
                d += f" ({out['alpha_before']:,.3f} -> {out['alpha_after']:,.3f} alpha per epoch)"
            print(d)
        if out["clipped"]:
            print("  miner   your weight  consensus   kept   lost")
            for r in out["clipped"][:8]:
                print(f"  {r['uid']:>5}  {r['weight']*100:9.2f}%  {r['consensus']*100:8.2f}%  {r['kept']*100:5.2f}%  {r['lost']*100:5.2f}%")
        print(f"miners whose incentive moves: {out['miners_moved']}; note: {out['caveat']}")
        if out["forecast_basis"] == "last_stored":
            print(f"commit-reveal subnet: the {out['vtrust_before']:.4f} -> {out['vtrust_after']:.4f} above is your row against the rows revealed so far "
                  "(the pass/fail check uses it). The other validators' new rows are encrypted until they are revealed, so it is not a "
                  f"forecast: as a guess of the number the chain stores, last epoch's value ({out['forecast']:.4f}) was closer in the backtest.")
        print("PASS" if out["pass"] else "FAIL: " + "; ".join(out["fails"]))
    sys.exit(0 if out["pass"] else 1)


def _watch(a):
    """Pre-flight the validator's current row once per epoch; alert when a threshold fails."""
    from . import preflight as pf
    if a.min_vtrust is None and a.max_drop is None and a.max_clipped is None:
        sys.exit("error: watch needs a threshold: --min-vtrust, --max-drop or --max-clipped")
    seen = None
    while True:
        if a.offline:
            x, b = _inputs(a.netuid, a.network, a.offline); info = None
        else:
            from . import chain
            try:
                x, bd, info = chain.fetch_current_inputs(_connect(a.network), a.netuid)
                b = bonds.BondInputs.from_dict(bd) if x is not None else None
            except Exception as e:
                print(f"{time.strftime('%H:%M:%S')} chain read failed ({type(e).__name__}); retrying", file=sys.stderr)
                if a.once:
                    sys.exit(2)
                time.sleep(a.every); continue
            if x is None:
                sys.exit(f"error: subnet {a.netuid} not found")
        v = _uid(x, a.validator)
        if seen != x.block or a.once:
            seen = x.block
            out = pf.preflight(x, b, v, None, min_vtrust=a.min_vtrust, max_drop=a.max_drop, max_clipped=a.max_clipped)
            if info:
                out.update(blocks_left=info["blocks_left"], read_at_block=info["head"])
            head = f"{time.strftime('%Y-%m-%d %H:%M:%S')} SN{x.netuid} UID {v} epoch {x.block:,}: validator trust {out['vtrust_after']:.4f}, " \
                   f"clipped {out['clipped_share'] * 100:.1f}%"
            if out["pass"]:
                print(head + " - ok", flush=True)
            else:
                print(head + " - ALERT: " + "; ".join(out["fails"]), flush=True)
                if a.webhook:
                    _post(a.webhook, out)
            if a.once:
                sys.exit(0 if out["pass"] else 1)
        time.sleep(a.every)


def _post(url: str, report: dict):
    import urllib.request
    text = f"Yuma Replay: SN{report['netuid']} UID {report['validator']}: " + "; ".join(report["fails"])
    body = json.dumps({"text": text, "content": text, "report": report}).encode()   # Slack reads text, Discord content
    try:
        urllib.request.urlopen(urllib.request.Request(url, body, {"Content-Type": "application/json"}), timeout=10).read()
    except Exception as e:
        print(f"webhook failed: {type(e).__name__}: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
