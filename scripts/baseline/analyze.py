"""Offline: score our method and the two Taostats-style baselines on every selected drop. No network.

For each drop (inputs/<netuid>_<E>.json.gz for E1 and E2, cached by fetch.py):
  1. exactness: replay both epochs with yumareplay and compare every UID's incentive with the chain's stored u16;
     drops whose replay is not exact at E1 or E2 are written with excluded=true and not scored.
  2. single inputs: every validator (same hotkey at E1 and E2, active permitted stake in either epoch) whose weight row
     or last_update changed, and every one whose stake or permit changed; E2 is replayed with only that input set back
     to its E1 value. restored = (u16_cf - u16_E2) / (u16_E1 - u16_E2) for the UID (the referee for every method).
  3. METHOD (ours): the single input with the largest restored share.
  4. BASELINE 1: validator with the largest stake_E2 * (normalised weight on the UID at E1 - at E2), weights as stored
     (row / row sum, what a weight-history view shows). BASELINE 2: the largest-stake validator among those whose
     normalised weight on the UID fell. Each is scored by reverting that validator's weight row (+ last_update).
     If no validator's weight on the UID fell, the baseline names nobody and scores 0.
  5. greedy minimal set over all single inputs (best first, as s1 followup.py) until >= 90% restored.
  6. group reverts and the cause class.
Output: cases.jsonl (one line per drop)."""
import argparse, copy, gzip, json, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import numpy as np
from yumareplay.yuma import EpochInputs, chain_u16, run_epoch


def load(p):
    d = json.load(gzip.open(p, "rt"))
    return EpochInputs.from_dict(d)


def u16(x, uid):
    return int(run_epoch(x).incentive_u16[uid])


def revert_row(x1, y, v, keep_lu=False):
    y = copy.deepcopy(y)
    if v in x1.weights: y.weights[v] = dict(x1.weights[v])
    else: y.weights.pop(v, None)
    if not keep_lu:
        y.last_update[v] = x1.last_update[v]
    return y


def revert_stake(x1, y, v):
    y = copy.deepcopy(y)
    y.stake[v] = x1.stake[v]; y.validator_permit[v] = x1.validator_permit[v]
    return y


def apply(x1, y, inp):
    kind, v = inp
    return revert_row(x1, y, v) if kind == "weights" else revert_stake(x1, y, v)


def norm_w(x, v, uid):
    row = x.weights.get(v, {})
    s = sum(row.values())
    return row.get(uid, 0.0) / s if s > 0 else 0.0


def analyze(c, inputs_dir, greedy_cap=40):
    n_, uid = c["netuid"], c["uid"]
    x1 = load(f"{inputs_dir}/{n_}_{c['E1']}.json.gz"); x2 = load(f"{inputs_dir}/{n_}_{c['E2']}.json.gz")
    r1, r2 = run_epoch(x1), run_epoch(x2)
    q1, q2 = chain_u16(x1), chain_u16(x2)
    out = {k: c[k] for k in ("netuid", "uid", "hotkey", "E1", "E2", "tempo", "commit_reveal", "inc_E1", "inc_E2", "rel_drop")}
    out.update({"n_E1": x1.n, "n_E2": x2.n, "kappa": x2.kappa, "activity_cutoff": x2.activity_cutoff,
                "cr_flag_hparams_E2": x2.meta.get("commit_reveal"), "yuma_version": x2.meta.get("yuma_version"),
                "uids_differ_E1": int((r1.incentive_u16 != q1[: x1.n]).sum()) if len(q1) >= x1.n else None,
                "uids_differ_E2": int((r2.incentive_u16 != q2[: x2.n]).sum()) if len(q2) >= x2.n else None,
                "chain_uid_E1": int(q1[uid]), "chain_uid_E2": int(q2[uid]),
                "replay_uid_E1": int(r1.incentive_u16[uid]), "replay_uid_E2": int(r2.incentive_u16[uid]),
                "scan_matches_inputs": int(q1[uid]) == c["inc_E1"] and int(q2[uid]) == c["inc_E2"]})
    exact = out["uids_differ_E1"] == 0 and out["uids_differ_E2"] == 0
    out["replay_exact"] = exact
    if not exact or not out["scan_matches_inputs"]:
        out["excluded"] = True
        out["excluded_reason"] = "replay not bit-exact with chain" if not exact else "stored incentive at E1/E2 differs from scan"
        return out
    a, b = out["replay_uid_E1"], out["replay_uid_E2"]
    delta = a - b
    share = lambda u: (u - b) / delta
    hk1, hk2 = x1.meta["hotkeys"], x2.meta["hotkeys"]
    n = min(x1.n, x2.n)
    same = [v for v in range(n) if hk1[v] == hk2[v]]
    vals = [v for v in same if r1.stake[v] > 0 or r2.stake[v] > 0]
    singles = []
    for v in vals:
        w1, w2 = x1.weights.get(v, {}), x2.weights.get(v, {})
        if w1 != w2 or x1.last_update[v] != x2.last_update[v]:
            uu = u16(revert_row(x1, x2, v), uid)
            uk = u16(revert_row(x1, x2, v, keep_lu=True), uid)
            singles.append({"input": f"weights[{v}]", "kind": "weights", "validator": v, "hotkey": hk2[v], "u16": uu,
                            "restored": round(share(uu), 6), "restored_row_only": round(share(uk), 6), "w_uid_norm_E1": round(norm_w(x1, v, uid), 6),
                            "w_uid_norm_E2": round(norm_w(x2, v, uid), 6), "lu_E1": x1.last_update[v], "lu_E2": x2.last_update[v],
                            "row_changed": w1 != w2, "stake_E2": x2.stake[v], "active_stake_share_E2": round(float(r2.stake[v]), 6)})
        if x1.stake[v] != x2.stake[v] or x1.validator_permit[v] != x2.validator_permit[v]:
            uu = u16(revert_stake(x1, x2, v), uid)
            singles.append({"input": f"stake[{v}]", "kind": "stake", "validator": v, "hotkey": hk2[v], "u16": uu,
                            "restored": round(share(uu), 6), "restored_row_only": round(share(uu), 6), "stake_E1": x1.stake[v], "stake_E2": x2.stake[v],
                            "permit_E1": x1.validator_permit[v], "permit_E2": x2.validator_permit[v]})
    singles.sort(key=lambda s: -s["restored"])
    out["replay_drop_u16"] = delta
    out["n_single_inputs"] = len(singles)
    out["n_changed_rows"] = sum(s["kind"] == "weights" for s in singles)
    out["n_changed_stakes"] = sum(s["kind"] == "stake" for s in singles)
    top = singles[0] if singles else None
    out["ours"] = {k: top[k] for k in ("input", "kind", "validator", "hotkey", "u16", "restored")} if top else None
    out["ours_restored"] = top["restored"] if top else 0.0
    out["top_singles"] = singles[:8]
    # sensitivity: rows reverted WITHOUT their last_update (validator keeps its E2 activity); stake inputs unchanged
    top_k = max(singles, key=lambda s: s["restored_row_only"]) if singles else None
    out["ours_row_only"] = {"input": top_k["input"], "validator": top_k["validator"], "restored": top_k["restored_row_only"]} if top_k else None
    out["ours_restored_row_only"] = top_k["restored_row_only"] if top_k else 0.0
    # baselines: what a weight-history view shows (stored rows normalised to sum 1, validator stake)
    cand = []
    for v in same:
        if not (x1.validator_permit[v] or x2.validator_permit[v]) or x2.stake[v] <= 0:
            continue
        d = norm_w(x1, v, uid) - norm_w(x2, v, uid)
        if d > 1e-12:
            cand.append((v, d, x2.stake[v]))
    out["n_validators_weight_fell"] = len(cand)
    for name, key in (("baseline1", lambda t: t[2] * t[1]), ("baseline2", lambda t: t[2])):
        if not cand:
            out[name] = None; out[name + "_restored"] = 0.0; out[name + "_restored_row_only"] = 0.0
            continue
        v, d, s = max(cand, key=key)
        uu = u16(revert_row(x1, x2, v), uid)
        uk = u16(revert_row(x1, x2, v, keep_lu=True), uid)
        out[name + "_restored_row_only"] = round(share(uk), 6)
        out[name] = {"validator": v, "hotkey": hk2[v], "stake_E2": s, "w_uid_norm_drop": round(d, 6),
                     "score": round(key((v, d, s)), 6), "u16": uu, "restored": round(share(uu), 6), "restored_row_only": round(share(uk), 6),
                     "same_validator_as_ours": bool(top and top["validator"] == v),
                     "same_input_as_ours": bool(top and top["kind"] == "weights" and top["validator"] == v)}
        out[name + "_restored"] = round(share(uu), 6)
    # greedy minimal set over all single inputs
    pool = [(s["kind"], s["validator"]) for s in singles]
    y, steps, cur = copy.deepcopy(x2), [], 0.0
    while pool and len(steps) < greedy_cap and cur < 0.9:
        best = max(pool, key=lambda inp: share(u16(apply(x1, y, inp), uid)))
        y = apply(x1, y, best); pool.remove(best)
        cur = share(u16(y, uid))
        steps.append({"input": f"{best[0]}[{best[1]}]", "restored": round(cur, 6)})
    out["single_cause_ge_90"] = bool(top and top["restored"] >= 0.9)
    # extra: same-size set named by baseline 1's ranking (top-k validators by stake x weight drop), k = our greedy set size
    k = len(steps)
    ranked = [v for v, d, s in sorted(cand, key=lambda t: -(t[2] * t[1]))][:k]
    y = copy.deepcopy(x2)
    for v in ranked:
        y = revert_row(x1, y, v)
    out["baseline1_topk"] = {"k": k, "validators": ranked, "restored": round(share(u16(y, uid)), 6)}
    out["greedy_steps"] = steps
    out["minimal_set_size"] = len(steps) if cur >= 0.9 else None
    out["minimal_set_restored"] = round(cur, 6)
    # groups
    groups = {}
    y = copy.deepcopy(x2)
    for v in same:
        y = revert_row(x1, y, v)
    groups["all_weight_rows"] = share(u16(y, uid))
    y = copy.deepcopy(x2)
    for v in same:
        y = revert_stake(x1, y, v)
    groups["all_stake_permits"] = share(u16(y, uid))
    replaced = [v for v in range(n) if hk1[v] != hk2[v]]
    out["n_replaced_uids"] = len(replaced) + abs(x1.n - x2.n)
    if x1.n == x2.n:
        y = copy.deepcopy(x2)
        for v in replaced:
            y = revert_stake(x1, revert_row(x1, y, v), v)
            y.block_at_registration[v] = x1.block_at_registration[v]
        groups["registrations_of_others"] = share(u16(y, uid))
        y = copy.deepcopy(x2); y.kappa, y.activity_cutoff = x1.kappa, x1.activity_cutoff
        groups["hyperparams_kappa_activity_cutoff"] = share(u16(y, uid))
        y = copy.deepcopy(x2); y.block = x1.block
        groups["block_age_only (activity cutoff)"] = share(u16(y, uid))
        y = copy.deepcopy(x1); y.block = x2.block
        groups["everything_but_block"] = share(u16(y, uid))
    out["groups"] = {k: round(v, 6) for k, v in groups.items()}
    nobody = float((r2.stake * (r2.W[:, uid] > 0)).sum()) == 0.0
    out["no_validator_weights_uid_E2"] = nobody
    out["no_validator_weights_uid_E1"] = float((r1.stake * (r1.W[:, uid] > 0)).sum()) == 0.0
    via = "CR reveal" if x2.meta.get("commit_reveal") else "set_weights"
    if top and top["restored"] >= 0.9:
        cls = f"validator row change ({via})" if top["kind"] == "weights" else "stake change"
    else:
        names = {"all_weight_rows": f"validator row change ({via})", "all_stake_permits": "stake change",
                 "registrations_of_others": "registration/dereg of others", "hyperparams_kappa_activity_cutoff": "hyperparameter",
                 "block_age_only (activity cutoff)": "validator went past activity cutoff (no new weights)"}
        g = {k: v for k, v in groups.items() if k in names}
        k = max(g, key=g.get)
        cls = names[k] if g[k] >= 0.5 else "mixed/unexplained by any one group"
    out["cause_class"] = cls
    out["excluded"] = False
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sel", default="selected.json")
    ap.add_argument("--inputs", default="inputs")
    ap.add_argument("--out", default="cases.jsonl")
    a = ap.parse_args()
    sel = json.load(open(a.sel))["selected"]
    with open(a.out, "w") as f:
        for c in sel:
            t0 = time.time()
            try:
                r = analyze(c, a.inputs)
            except FileNotFoundError as e:
                r = {k: c[k] for k in ("netuid", "uid", "E1", "E2", "commit_reveal")}
                r.update({"excluded": True, "excluded_reason": "inputs not fetched: " + str(e)[:120]})
            r["t_analyze_s"] = round(time.time() - t0, 2)
            f.write(json.dumps(r) + "\n"); f.flush()
            print(json.dumps({k: r.get(k) for k in ("netuid", "uid", "excluded", "ours_restored", "baseline1_restored",
                                                     "baseline2_restored", "minimal_set_size", "cause_class", "t_analyze_s")}), flush=True)


if __name__ == "__main__":
    main()
