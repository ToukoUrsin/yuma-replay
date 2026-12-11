"""Aggregate cases.jsonl into RESULT numbers: means, paired differences with bootstrap 95% CIs (10,000 resamples over
cases, fixed seed), agreement, single-cause sufficiency, cause classes. Prints JSON (summary.json)."""
import json, sys
from collections import Counter

import numpy as np

rows = [json.loads(l) for l in open(sys.argv[1] if len(sys.argv) > 1 else "cases.jsonl")]
inc = [r for r in rows if not r.get("excluded")]
exc = [r for r in rows if r.get("excluded")]
rng = np.random.default_rng(20261211)
B = 10000


def boot(d):
    d = np.asarray(d, float)
    idx = rng.integers(0, len(d), size=(B, len(d)))
    m = d[idx].mean(1)
    return [round(float(np.percentile(m, 2.5)), 4), round(float(np.percentile(m, 97.5)), 4)]


def stats(key, clip=False):
    v = np.array([r[key] for r in inc], float)
    return np.clip(v, 0, 1) if clip else v


out = {"n_drops_selected": len(rows), "n_excluded": len(exc), "excluded_reasons": dict(Counter(r.get("excluded_reason") for r in exc)),
       "n": len(inc), "subnets": len({r["netuid"] for r in inc}), "commit_reveal_cases": sum(bool(r["commit_reveal"]) for r in inc),
       "E2_range": [min(r["E2"] for r in inc), max(r["E2"] for r in inc)] if inc else None}
for clip in (False, True):
    tag = "clipped01" if clip else "raw"
    o, b1, b2 = stats("ours_restored", clip), stats("baseline1_restored", clip), stats("baseline2_restored", clip)
    out[tag] = {
        "mean_ours": round(float(o.mean()), 4), "mean_baseline1": round(float(b1.mean()), 4), "mean_baseline2": round(float(b2.mean()), 4),
        "median_ours": round(float(np.median(o)), 4), "median_baseline1": round(float(np.median(b1)), 4), "median_baseline2": round(float(np.median(b2)), 4),
        "diff_ours_minus_b1": round(float((o - b1).mean()), 4), "ci95_ours_minus_b1": boot(o - b1),
        "diff_ours_minus_b2": round(float((o - b2).mean()), 4), "ci95_ours_minus_b2": boot(o - b2),
        "ci95_mean_ours": boot(o), "ci95_mean_b1": boot(b1), "ci95_mean_b2": boot(b2),
        "cases_ours_better_b1": int((o - b1 > 1e-9).sum()), "cases_equal_b1": int((abs(o - b1) <= 1e-9).sum()),
        "cases_ours_better_b2": int((o - b2 > 1e-9).sum()), "cases_equal_b2": int((abs(o - b2) <= 1e-9).sum()),
        "cases_ge90_ours": int((o >= 0.9).sum()), "cases_ge90_b1": int((b1 >= 0.9).sum()), "cases_ge90_b2": int((b2 >= 0.9).sum()),
    }
o, b1, b2 = stats("ours_restored_row_only"), stats("baseline1_restored_row_only"), stats("baseline2_restored_row_only")
out["row_only_variant"] = {"mean_ours": round(float(o.mean()), 4), "mean_baseline1": round(float(b1.mean()), 4), "mean_baseline2": round(float(b2.mean()), 4),
                           "diff_ours_minus_b1": round(float((o - b1).mean()), 4), "ci95_ours_minus_b1": boot(o - b1),
                           "diff_ours_minus_b2": round(float((o - b2).mean()), 4), "ci95_ours_minus_b2": boot(o - b2),
                           "cases_ours_better_b1": int((o - b1 > 1e-9).sum()), "cases_ours_better_b2": int((o - b2 > 1e-9).sum())}
multi = [r for r in inc if not r["single_cause_ge_90"]]
out["not_single_cause"] = {"n": len(multi), "mean_ours_single": round(float(np.mean([r["ours_restored"] for r in multi])), 4) if multi else None,
                           "mean_baseline1": round(float(np.mean([r["baseline1_restored"] for r in multi])), 4) if multi else None,
                           "reached_90_with_set": sum(r["minimal_set_size"] is not None for r in multi),
                           "mean_minimal_set_restored": round(float(np.mean([r["minimal_set_restored"] for r in multi if r["minimal_set_size"]])), 4) if multi else None}
ms = [r for r in multi if r["minimal_set_size"]]
if ms:
    o = np.array([r["minimal_set_restored"] for r in ms]); bk = np.array([r["baseline1_topk"]["restored"] for r in ms])
    out["multi_cause_sets"] = {"n": len(ms), "mean_ours_greedy_set": round(float(o.mean()), 4), "mean_baseline1_topk_same_size": round(float(bk.mean()), 4),
                               "diff": round(float((o - bk).mean()), 4), "ci95_diff": boot(o - bk),
                               "cases_ours_better": int((o - bk > 1e-9).sum()), "cases_equal": int((abs(o - bk) <= 1e-9).sum()),
                               "cases_baseline_better": int((bk - o > 1e-9).sum()), "set_size_mean": round(float(np.mean([r["minimal_set_size"] for r in ms])), 2)}
ties = [r for r in inc if r.get("baseline1") and not r["baseline1"]["same_validator_as_ours"]]
out["different_validator_cases"] = [{"netuid": r["netuid"], "uid": r["uid"], "ours": r["ours"]["input"], "ours_restored": r["ours_restored"],
                                     "b1": r["baseline1"]["validator"], "b1_restored": r["baseline1_restored"]} for r in ties]
for name in ("baseline1", "baseline2"):
    named = [r for r in inc if r.get(name)]
    out[name + "_names_nobody"] = len(inc) - len(named)
    out[name + "_names_different_validator"] = sum(not r[name]["same_validator_as_ours"] for r in named) + out[name + "_names_nobody"]
    out[name + "_names_different_input"] = sum(not r[name]["same_input_as_ours"] for r in named) + out[name + "_names_nobody"]
out["ours_kind"] = dict(Counter(r["ours"]["kind"] if r.get("ours") else "none" for r in inc))
out["single_cause_ge_90"] = sum(r["single_cause_ge_90"] for r in inc)
out["minimal_set_size_hist"] = dict(Counter(str(r["minimal_set_size"]) for r in inc))
out["cause_class"] = dict(Counter(r["cause_class"] for r in inc))
out["no_validator_weights_uid_E2"] = sum(r["no_validator_weights_uid_E2"] for r in inc)
out["rel_drop_hist"] = dict(Counter("100%" if r["rel_drop"] >= 0.9999 else ("90-99%" if r["rel_drop"] >= 0.9 else ("50-90%" if r["rel_drop"] >= 0.5 else "30-50%")) for r in inc))
print(json.dumps(out, indent=1))
