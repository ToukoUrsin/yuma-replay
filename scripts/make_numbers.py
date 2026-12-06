"""Build numbers.json (every number the site shows) from data/verify.jsonl + data/epochs."""
from __future__ import annotations

import gzip, json, statistics, sys, time

import numpy as np
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from yumareplay import bonds, explain, yuma  # noqa: E402

THRESH = 0.01
STRICT = 0.001


def bond_row(x, res) -> dict:
    """Dividends, consensus and every mechanism's incentive replayed from data/bonds, against what the chain stored."""
    f = ROOT / "data" / "bonds" / f"{x.netuid}.json.gz"
    if not f.exists() or x.meta.get("epoch_consensus") not in (None, 0):
        return {}
    b = bonds.BondInputs.load(f)
    if b.block != x.block:
        return {}
    s = bonds.replay(x, b)
    n = x.n
    cd = bonds.chain_vec(b.chain_dividends_u16, n)
    cc = bonds.chain_vec(b.chain_consensus_u16, n)
    em = bonds.chain_vec(b.chain_emission_rao, n)
    mech_differ = sum(int((rm.incentive_u16 != bonds.chain_vec(m.chain_incentive_u16, n)).sum()) for m, rm, _ in s.mechanisms)
    # why each UID that the chain paid nothing (not a validator, not the owner's UID) got nothing, from mechanism 0
    vp = np.asarray(x.validator_permit[:n], bool)
    causes = {}
    immune = 0
    for u in range(n):
        if em[u] > 0 or u == x.owner_uid or (vp[u] and res.stake[u] > 0):
            continue
        code = explain._cause(x, res, u)["code"] if len(s.mechanisms) == 1 else "other_mechanism"
        causes[code] = causes.get(code, 0) + 1
        immune += x.block - int(x.block_at_registration[u]) < b.immunity_period
    return dict(div_differ=int((s.dividends_u16 != cd).sum()), div_max_off=int(abs(s.dividends_u16 - cd).max()),
                cons_differ=int((s.consensus_u16 != cc).sum()), mech_differ=mech_differ, mechanisms=len(s.mechanisms),
                yuma3=b.yuma3, liquid_alpha=b.liquid_alpha, validators_paid=int((cd > 0).sum()),
                zero=sum(causes.values()), zero_causes=causes, zero_immune=int(immune),
                emission_alpha=round(float(em.sum()) / 1e9, 3))


def main():
    # recompute every replay from the recorded chain inputs, so this file is reproducible offline
    rows = []
    for f in sorted((ROOT / "data" / "epochs").glob("*.json"), key=lambda p: int(p.stem)):
        x = yuma.EpochInputs.from_dict(json.loads(f.read_text()))
        res = yuma.run_epoch(x)
        ci = [c for c in x.chain_incentive]
        c16 = yuma.chain_u16(x)
        q, qn = res.incentive_u16, yuma.to_u16(yuma.naive_incentive(x))
        rows.append(dict(netuid=x.netuid, name=x.meta.get("name", ""), block=x.block, n=x.n,
                         consensus=x.meta.get("epoch_consensus"), yuma=x.meta.get("yuma_version"),
                         commit_reveal=x.meta.get("commit_reveal"), validators=int((res.stake > 0).sum()),
                         earning=sum(1 for c in ci if c > 1e-9), l1=round(yuma.l1(res.incentive, ci), 6),
                         l1_naive=round(yuma.l1(yuma.naive_incentive(x), ci), 6),
                         differ=int((q != c16).sum()), differ_naive=int((qn != c16).sum()),
                         max_units_off=int(abs(q - c16).max()) if x.n else 0, **bond_row(x, res)))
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
    # past epochs (data/history, recorded by scripts/record_history.py): same bit-exact check
    hist = {"subnets": 0, "epochs": 0, "exact": 0, "uids": 0, "differ": 0, "block_min": None}
    yset = {r["netuid"] for r in ym}
    for f in sorted((ROOT / "data" / "history").glob("*.json.gz"), key=lambda p: int(p.name.split(".")[0])):
        eps = json.load(gzip.open(f, "rt"))
        eps = [e for e in eps if e["netuid"] in yset]
        if not eps:
            continue
        hist["subnets"] += 1
        for e in eps:
            x = yuma.EpochInputs.from_dict(e)
            d = int((yuma.run_epoch(x).incentive_u16 != yuma.chain_u16(x)).sum())
            hist["epochs"] += 1; hist["exact"] += d == 0; hist["uids"] += x.n; hist["differ"] += d
            hist["block_min"] = min(x.block, hist["block_min"] or x.block)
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
            # bit-exact: the replay, stored the way the chain stores it (floor(x * 65535)), equals the chain's u16 for every UID
            "exact": sum(1 for r in ym if r["differ"] == 0),
            "exact_naive": sum(1 for r in ym if r["differ_naive"] == 0),
            "spread_exact": sum(1 for r in spread if r["differ"] == 0),
            "spread_exact_naive": sum(1 for r in spread if r["differ_naive"] == 0),
            "uids": sum(r["n"] for r in ym),
            "uids_differ": sum(r["differ"] for r in ym),
            "uids_differ_naive": sum(r["differ_naive"] for r in ym),
            "not_exact": [{"netuid": r["netuid"], "uids": r["differ"], "max_units_off": r["max_units_off"]} for r in ym if r["differ"]],
        },
        "bonds": bonds_summary(ym),
        "history": hist,
        "example": example or {"netuid": ok[0]["netuid"], "uid": 0},
        "preflight": preflight_summary(ROOT / "data" / "preflight_backtest.jsonl"),
        "preflight_example": preflight_example(),
        "clipping": clipping_scan(),
        "localnet": localnet_run(),
    }
    (ROOT / "numbers.json").write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out, indent=1))


def bonds_summary(ym: list[dict]) -> dict:
    br = [r for r in ym if "div_differ" in r]
    zc = {}
    for r in br:
        for k, v in r["zero_causes"].items():
            zc[k] = zc.get(k, 0) + v
    return {
        "subnets": len(br), "uids": sum(r["n"] for r in br),
        "dividends_exact": sum(1 for r in br if r["div_differ"] == 0),
        "dividends_uids_differ": sum(r["div_differ"] for r in br),
        "consensus_exact": sum(1 for r in br if r["cons_differ"] == 0),
        "consensus_uids_differ": sum(r["cons_differ"] for r in br),
        "all_mechanisms_exact": sum(1 for r in br if r["mech_differ"] == 0),
        "multi_mechanism": [r["netuid"] for r in br if r["mechanisms"] > 1],
        "yuma3": sum(1 for r in br if r["yuma3"]), "liquid_alpha": sum(1 for r in br if r["yuma3"] and r["liquid_alpha"]),
        "original": sum(1 for r in br if not r["yuma3"]),
        "dividends_not_exact": [{"netuid": r["netuid"], "uids": r["div_differ"], "max_units_off": r["div_max_off"]} for r in br if r["div_differ"]],
        "zero_paid": sum(r["zero"] for r in br), "zero_causes": dict(sorted(zc.items(), key=lambda kv: -kv[1])),
        "zero_immune": sum(r["zero_immune"] for r in br),
    }


def localnet_run() -> dict | None:
    """The set_weights guard on a local subtensor chain, read from its transcript (docs/localnet-set-weights.txt,
    written by scripts/localnet_demo.py)."""
    import re
    f = ROOT / "docs" / "localnet-set-weights.txt"
    if not f.exists():
        return None
    t = f.read_text()
    g = lambda p: (re.search(p, t) or [None, None])[1]
    stored, pred = g(r"ValidatorTrust val1 stored: ([\d.]+)"), g(r"pre-flight predicted: ([\d.]+)")
    return {"source": "docs/localnet-set-weights.txt", "bad_row_blocked": "PreflightBlocked" in t and "unchanged: True" in t,
            "bad_row_vtrust_after": float(g(r"vtrust_after=([\d.]+) clipped_share=1") or "nan"),
            "good_row_extrinsic": g(r'"extrinsic_id": "([\d-]+)"'), "good_row_weights_match": "match: True" in t,
            "vtrust_predicted": float(pred), "vtrust_stored": float(stored), "vtrust_diff": round(float(stored) - float(pred), 6)}


def clipping_scan() -> dict:
    """Share of each active validator's row that consensus clipped away, at the recorded epoch of every Yuma subnet
    (data/epochs): what pre-flight would have shown each of them before they sent."""
    import numpy as np
    from yumareplay import explain
    c, st, subs, over, rows = [], [], set(), set(), []
    for f in sorted((ROOT / "data" / "epochs").glob("*.json"), key=lambda p: int(p.stem)):
        x = yuma.EpochInputs.from_dict(json.loads(f.read_text()))
        if not explain.is_yuma(x):
            continue
        r = yuma.run_epoch(x)
        for v in range(x.n):
            if r.stake[v] > 0 and r.W[v].sum() > 0:
                k = float(r.W[v].sum() - r.Wc[v].sum())
                c.append(k); st.append(float(r.stake[v])); subs.add(x.netuid)
                rows.append({"netuid": x.netuid, "uid": v, "clipped": round(k, 4), "stake": round(float(r.stake[v]), 4)})
                if k > 0.10:
                    over.add(x.netuid)
    c, st = np.array(c), np.array(st)   # st: the validator's share of its subnet's active stake
    # every validator's clipped share, for the page and the film (one row per active validator)
    (ROOT / "data" / "clipping_scan.json").write_text(json.dumps(rows) + "\n")
    return {"source": "data/clipping_scan.json", "subnets": len(subs), "validators": len(c), "clipped_over_10pct": int((c > 0.10).sum()),
            "clipped_over_25pct": int((c > 0.25).sum()), "clipped_over_50pct": int((c > 0.50).sum()),
            "subnets_with_one_over_10pct": len(over), "mean_clipped": round(float(c.mean()), 4),
            # most heavily clipped rows belong to small validators: how many hold at least 1% of their subnet's stake
            "clipped_over_10pct_with_1pct_stake": int(((c > 0.10) & (st >= 0.01)).sum()),
            "clipped_over_50pct_with_1pct_stake": int(((c > 0.50) & (st >= 0.01)).sum()),
            "validators_with_1pct_stake": int((st >= 0.01).sum())}


def preflight_example() -> dict | None:
    """SN13 validator UID 3 at the recorded epoch: its own row, a row moved wholly to miner 10, and the same 70% kept
    on miner 162 with the other 30% spread over the miners consensus scores (as the larger validators do)."""
    from yumareplay import bonds as B, preflight as pf, yuma
    f, bf = ROOT / "data/epochs/13.json", ROOT / "data/bonds/13.json.gz"
    if not f.exists():
        return None
    x = yuma.EpochInputs.from_dict(json.loads(f.read_text()))
    b = B.BondInputs.load(bf) if bf.exists() else None
    b = b if b is not None and b.block == x.block else None
    cur = pf.preflight(x, b, 3, None)
    bad = pf.preflight(x, b, 3, {10: 1.0}, max_drop=0.05)
    c = yuma.run_epoch(x).consensus
    rest = [u for u in range(x.n) if c[u] > 0 and u not in (72, 162)]
    fix = pf.preflight(x, b, 3, {162: 0.7, **{u: 0.3 / len(rest) for u in rest}})
    pick = lambda o: {k: o.get(k) for k in ("vtrust_before", "vtrust_after", "clipped_share", "dividends_before",
                                            "dividends_after", "alpha_before", "alpha_after", "miners_moved", "pass")}
    return {"netuid": 13, "validator": 3, "block": x.block, "current": pick(cur), "clipped_top": cur["clipped"][:2],
            "all_to_miner_10": {**pick(bad), "fails": bad["fails"]}, "spread_30pct": {**pick(fix), "miners": len(rest) + 1}}


def preflight_summary(path: Path) -> dict | None:
    """Backtest of pre-flight (scripts/backtest_preflight.py): for real weight changes, the validator trust pre-flight
    predicted when the validator set (or committed) its row vs what the chain stored at the next epoch, and vs
    persistence (the value the chain stored at the epoch before). Subnet-epochs where the chain stored no validator
    trust at all are left out. Predictions are rounded to u16 like the chain's."""
    import numpy as np
    if not path.exists():
        return None
    rows = {}
    for line in path.read_text().splitlines():
        r = json.loads(line)
        if "uid" in r:
            rows[(r["netuid"], r["E"], r["uid"])] = r
    groups = {}
    for r in rows.values():
        groups.setdefault((r["netuid"], r["E"]), []).append(r)
    live = [r for g in groups.values() if any(z["vt_chain"] or z["vt_prev"] for z in g) for r in g if r["row_changed"]]
    rng = np.random.default_rng(7)

    def forecast(r):
        # the forecast pre-flight reports (yumareplay.preflight): the replay, except on commit-reveal subnets for a row
        # used more than 60 blocks later (other validators' newer rows still encrypted): then the last stored value
        return r["vt_prev"] if r["cr"] and r["lead_blocks"] > 60 else round(r["vt_pred"] * 65535) / 65535

    def stats(S, f=None):
        if not S:
            return {"n": 0}
        p = np.array([f(r) if f else round(r["vt_pred"] * 65535) / 65535 for r in S])
        c = np.array([r["vt_chain"] for r in S]); q = np.array([r["vt_prev"] for r in S])
        ep, eq = np.abs(p - c), np.abs(q - c)
        d = eq - ep
        boot = np.sort([d[rng.integers(0, len(d), len(d))].mean() for _ in range(4000)])
        rp = np.array([round(r["vt_pred"] * 65535) / 65535 for r in S])
        inr = (c >= np.minimum(rp, q) - 0.01) & (c <= np.maximum(rp, q) + 0.01)
        moved = np.abs(c - q) > 0.01
        flag = np.abs(p - q) > 0.01
        right = flag & moved & (np.sign(p - q) == np.sign(c - q))
        return {"n": len(S), "subnets": len({r["netuid"] for r in S}),
                "mae_pred": round(float(ep.mean()), 5), "mae_persist": round(float(eq.mean()), 5),
                "diff_ci95": [round(float(boot[100]), 5), round(float(boot[3899]), 5)],
                "pred_closer": int((ep < eq - 1e-9).sum()), "persist_closer": int((eq < ep - 1e-9).sum()),
                "within_0_01_pred": int((ep <= 0.01).sum()), "within_0_01_persist": int((eq <= 0.01).sum()),
                "moved": int(moved.sum()), "moved_caught": int(right.sum()), "flagged": int(flag.sum()),
                "in_range": int(inr.sum()),
                "big_moves": int((eq > 0.05).sum()),
                "big_moves_mae_pred": round(float(ep[eq > 0.05].mean()), 4) if (eq > 0.05).any() else None,
                "big_moves_mae_persist": round(float(eq[eq > 0.05].mean()), 4) if (eq > 0.05).any() else None}

    near = [r for r in live if r["lead_blocks"] <= 60]
    # the 60-block rule was chosen on the subnet-epochs in this file; the rest are held out
    rf = path.parent / "preflight_backtest_rule_epochs.json"
    chosen = set(json.loads(rf.read_text())) if rf.exists() else set()
    held = [r for r in near if f"{r['netuid']}:{r['E']}" not in chosen]
    return {
        "source": "data/preflight_backtest.jsonl", "cases": len(live), "subnets": len({r["netuid"] for r in live}),
        "epochs": sorted({r["E"] for r in live})[:1] + sorted({r["E"] for r in live})[-1:],
        "all": stats(live), "plain": stats([r for r in live if not r["cr"]]), "commit_reveal": stats([r for r in live if r["cr"]]),
        "within_60_blocks": stats(near), "within_60_blocks_plain": stats([r for r in near if not r["cr"]]),
        "within_60_blocks_commit_reveal": stats([r for r in near if r["cr"]]),
        "within_60_blocks_held_out": stats(held),
        "over_60_blocks": stats([r for r in live if r["lead_blocks"] > 60]),
        "over_60_blocks_plain": stats([r for r in live if r["lead_blocks"] > 60 and not r["cr"]]),
        "over_60_blocks_commit_reveal": stats([r for r in live if r["lead_blocks"] > 60 and r["cr"]]),
        # the forecast rule (replay unless commit-reveal and > 60 blocks ahead) scored on every case, and on held-out epochs
        "forecast_rule": "pre-flight's replay, except on commit-reveal subnets more than 60 blocks before the row is used: the last stored validator trust",
        "forecast": stats(live, forecast),
        "forecast_held_out": stats([r for r in live if f"{r['netuid']}:{r['E']}" not in chosen], forecast),
        "forecast_plain": stats([r for r in live if not r["cr"]], forecast),
        "forecast_commit_reveal": stats([r for r in live if r["cr"]], forecast),
    }


if __name__ == "__main__":
    main()
