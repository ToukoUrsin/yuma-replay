"""Build numbers.json: every number the README, the hosted page and the film state, each with the file it comes from.

Runs from the repository alone (no network):

    python scripts/numbers.py

Inputs (all in the repo):
  data/proof/native-validation.json      subtensor's own epoch vs chain, one row per replayed finney epoch
  data/proof/baseline/{summary.json,cases.jsonl}   49 real pay drops: exact replay vs a weight-history reading
  data/proof/why/<case>.json             yuma why output (--json) for 5 real cases; <case>.first_run.json = first, uncached run
  data/proof/diff/*.json                 yuma diff output for three pairs of subtensor refs (+ the GitHub Action run)
  data/proof/rt481/sweep.json            every epoch of the 8 subnets with asymmetric splits under runtime 481 (funded vs paid)
  data/proof/block-timestamps.json       Timestamp.Now at the blocks that dates are given for
  data/proof/issue-365.json, subtensor-refs.json   public GitHub facts the README links to (read 11 Dec 2026)
  data/whys/*.json                       verdicts the hosted page serves without a new archive read
  data/index/meta.json                   the 14-day pay-drop index behind the hosted page
  native/spec_tags.json                  which runtime spec ran which block range
  native/runners.json                    prebuilt runner per runtime tag (release asset, sha256) that pip installs fetch
  data/proof/speed/timing-r2.json        20 fresh questions on the hosted page, wall time to the full verdict
  data/proof/speed/timing-r3.json        20 fresh questions from a drun machine, wall time to the first read (phase 1)
  data/whys/54_59_*, 21_64_*, 13_170_*   the ghost-commit and commit-reveal-mask verdicts the README names

Sections written here: native, baseline, drops, why, sn34, sn17, sn9, sn50, sn83, diff, rt481, index, whys, links.
Every other top-level key already in numbers.json (network, bonds, clipping, preflight, ...: the Yuma Replay
numbers from scripts/make_numbers.py) is kept as it is.
"""
from __future__ import annotations

import os
import sys

# this file is called numbers.py, which would shadow the standard library's numbers module: drop its folder from the path
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:] = [p for p in sys.path if os.path.abspath(p or os.curdir) != _HERE]

import datetime as dt  # noqa: E402
import glob  # noqa: E402
import json  # noqa: E402
import statistics  # noqa: E402
from pathlib import Path  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PROOF = ROOT / "data" / "proof"
OWN = ["native", "baseline", "drops", "why", "sn34", "sn17", "sn9", "sn50", "sn83", "diff", "rt481", "index", "whys", "links",
       "speed", "runners", "sn54", "sn21", "sn13", "validators"]


def rel(p: Path | str) -> str:
    return str(Path(p).resolve().relative_to(ROOT))


def load(p: Path):
    return json.loads(p.read_text())


def pct(x: float, nd: int = 1) -> float:
    return round(100.0 * x, nd)


def frac(a: int, b: int) -> str:
    return f"{a:,}/{b:,}"


def ts(block: int) -> str:
    b = load(PROOF / "block-timestamps.json")["blocks"][str(block)]
    return b["utc"]


def days_between(b1: int, b2: int) -> float:
    t = load(PROOF / "block-timestamps.json")["blocks"]
    return (t[str(b2)]["timestamp_ms"] - t[str(b1)]["timestamp_ms"]) / 86_400_000


# ---------------------------------------------------------------- native engine vs chain
def native() -> dict:
    """Every finney subnet with a Yuma epoch in the last 2 days (one latest epoch each), budgets from storage, no pin."""
    f = PROOF / "native-validation.json"
    nv = load(f)
    s, rows = nv["summary"], nv["rows"]
    done = [r for r in rows if r.get("byte_exact_pinned") is not None]
    exact = [r for r in done if r["byte_exact"]]
    pins = [r["budget_pin_rao"] for r in done if r.get("budget_pin_rao")]
    ex = s["byte_exact_exact_budgets"]
    excl = s.get("excluded", {})
    specs = {}
    for r in done:
        specs[str(r["spec"])] = specs.get(str(r["spec"]), 0) + 1
    older = {k: frac(v["exact"], v["replayed"]) for k, v in s.get("older_specs", {}).items()}
    return {
        "source": rel(f),
        "head_at_start": s["head_at_start"],
        "netuids_on_chain": s["netuids_on_chain"],
        "excluded": len(excl),
        "excluded_root": sum(1 for k in excl if k == "0"),
        "excluded_null_consensus": sum(1 for v in excl.values() if v.startswith("Null epoch consensus")),
        "subnets_with_recent_yuma_epoch": s["subnets_with_recent_yuma_epoch"],
        "current_spec": s["current_spec"],
        "specs_per_epoch": specs,
        "subnets_exact": ex["exact"], "subnets": ex["replayed"],
        "subnets_exact_frac": frac(ex["exact"], ex["replayed"]),
        "subnets_exact_of_total": frac(ex["exact"], s["subnets_with_recent_yuma_epoch"]),
        "commit_reveal": frac(s["commit_reveal"]["exact"], s["commit_reveal"]["replayed"]),
        "yuma3": frac(s["yuma3"]["exact"], s["yuma3"]["replayed"]),
        "multi_mechanism": frac(s["multi_mechanism"]["exact"], s["multi_mechanism"]["replayed"]),
        "liquid_alpha": frac(s["liquid_alpha"]["exact"], s["liquid_alpha"]["replayed"]),
        "older_specs": older,
        "replays": len(done), "replays_exact": len(exact),
        "specs": sorted({r["spec"] for r in done}),
        "payouts_exact": frac(s["uids_equal"], s["uids_total"]),
        "payout_uids_equal": s["uids_equal"], "payout_uids": s["uids_total"],
        "bonds_rows_exact": frac(s["bonds_rows_equal"], s["bonds_rows_total"]),
        "bonds_rows_equal": s["bonds_rows_equal"], "bonds_rows": s["bonds_rows_total"],
        # stored output vectors compared byte for byte, summed over every replay (9 per epoch, 11 on 2-mechanism subnets)
        "values_exact": frac(sum(r["vectors_equal"] for r in done), sum(r["vectors_total"] for r in done)),
        "bonds_equal": frac(sum(1 for r in done if r["bonds_equal"]), len(done)),
        "pinned": len(pins), "pinned_frac": frac(len(pins), len(done)),
        # the earlier budget derivation (block E+1's increment for block E's), kept for comparison: it needed a +-1 rao pin
        "old_derivation_unpinned": frac(s["byte_exact_dumped_budgets_unpinned"]["exact"], s["byte_exact_dumped_budgets_unpinned"]["replayed"]),
        "old_derivation_pinned_rows": len(s["pinned_rows"]),
        "exact_budget_model_check_equal": s["exact_budget_model_check_equal"],
        "read_from_lite": s["read_from_lite"],
        "replay_epoch_ms_median": s["replay_epoch_ms_median"], "replay_epoch_ms_max": s["replay_epoch_ms_max"],
        "runner_wall_ms_median": s["replay_wall_ms_median"], "dump_seconds_median": s["dump_seconds_median"],
        "mismatches": len(s["not_exact"]), "failed": len(s["failed"]),
    }


# ---------------------------------------------------------------- baseline test (49 real drops)
def baseline() -> tuple[dict, dict]:
    fs, fc = PROOF / "baseline" / "summary.json", PROOF / "baseline" / "cases.jsonl"
    s = load(fs)
    cases = [json.loads(l) for l in fc.read_text().splitlines() if l.strip()]
    raw = s["raw"]
    hist = {k: v for k, v in s["minimal_set_size_hist"].items()}
    multi_sizes = sorted(int(k) for k in hist if k not in ("1", "None"))
    single = [c["ours_restored"] for c in cases if c.get("ours_restored") is not None and c["ours_restored"] >= 0.9]
    ncs = s["not_single_cause"]
    mcs = s["multi_cause_sets"]
    b = {
        "source": [rel(fs), rel(fc)],
        "n": s["n"], "selected": s["n_drops_selected"], "excluded": s["n_excluded"], "subnets": s["subnets"],
        "commit_reveal_cases": s["commit_reveal_cases"], "e2_first": s["E2_range"][0], "e2_last": s["E2_range"][1],
        "e2_first_utc": ts(s["E2_range"][0]), "e2_last_utc": ts(s["E2_range"][1]),
        "mean_restored_ours_pct": pct(raw["mean_ours"]), "mean_restored_b1_pct": pct(raw["mean_baseline1"]),
        "mean_restored_b2_pct": pct(raw["mean_baseline2"]),
        "median_restored_ours_pct": pct(raw["median_ours"]),
        "ci95_mean_ours_pct": [pct(x) for x in raw["ci95_mean_ours"]],
        "diff_vs_b1_pp": pct(raw["diff_ours_minus_b1"]), "ci95_diff_vs_b1_pp": [pct(x) for x in raw["ci95_ours_minus_b1"]],
        "diff_vs_b2_pp": pct(raw["diff_ours_minus_b2"]), "ci95_diff_vs_b2_pp": [pct(x) for x in raw["ci95_ours_minus_b2"]],
        "same_restored_as_b1": raw["cases_equal_b1"], "ours_better_than_b1": raw["cases_ours_better_b1"],
        "b1_names_different_validator": s["baseline1_names_different_validator"],
        "b1_names_same_validator": s["n"] - s["baseline1_names_different_validator"],
        "different_validator_all_ties_at_0": all(c["ours_restored"] == 0 and c["b1_restored"] == 0 for c in s["different_validator_cases"]),
        "single_cause_ge90": s["single_cause_ge_90"],
        "not_single_cause": ncs["n"], "not_single_cause_mean_single_pct": pct(ncs["mean_ours_single"]),
        "multi_reached_90": ncs["reached_90_with_set"], "multi_mean_set_restored_pct": pct(ncs["mean_minimal_set_restored"]),
        "multi_set_size_min": multi_sizes[0], "multi_set_size_max": multi_sizes[-1],
        "multi_set_size_mean": mcs["set_size_mean"],
        "topk_heuristic_restored_pct": pct(mcs["mean_baseline1_topk_same_size"]),
        "topk_diff_pp": pct(mcs["diff"]), "topk_ci95_diff_pp": [pct(x) for x in mcs["ci95_diff"]],
        "minimal_set_size_hist": hist,
        "cause_class": s["cause_class"], "no_validator_weights_uid": s["no_validator_weights_uid_E2"],
        "drop_size_hist": s["rel_drop_hist"],
    }
    # film keys: drops.*
    d = {
        "source": rel(fc),
        "n": s["n"], "single_cause_n": len(single),
        "single_min_pct": pct(min(single)), "single_max_pct": pct(max(single)),
        "single_max_pct_capped": min(100.0, pct(max(single))),
        "multi_n": s["n"] - len(single),
        "set_sizes": f"{multi_sizes[0]}-{multi_sizes[-1]}",
        "subnets": s["subnets"], "commit_reveal": s["commit_reveal_cases"],
    }
    return b, d


# ---------------------------------------------------------------- yuma why, 5 real cases
def why_case(name: str) -> tuple[dict, dict, Path]:
    f = PROOF / "why" / f"{name}.json"
    return load(f), load(PROOF / "why" / f"{name}.first_run.json"), f


def match_str(m: dict | None) -> str | None:
    if not m:
        return None
    return f"{m['uids_equal']}/{m['uids']} UIDs, {m['vectors_equal']}/{m['vectors_total']} vectors, payouts {m['payout_uids_equal']}/{m['payout_uids']}"


def case_common(w: dict, first: dict, f: Path) -> dict:
    m = w["match"] or {}
    return {
        "source": [rel(f), rel(f.with_name(f.stem + ".first_run.json"))],
        "netuid": w["netuid"], "uid": w["uid"],
        "class": w["verdict"]["class"],
        "engine": w["engine"]["label"], "tag": w["engine"].get("tag_E2"),
        "e1_block": (w.get("epochs") or {}).get("E1"), "e2_block": (w.get("epochs") or {}).get("E2"),
        "match_e2": match_str(m.get("E2")), "match_e1": match_str(m.get("E1")),
        "exact": all(v["exact"] for v in m.values() if v),
        "budget_pin_rao": [v.get("budget_delta_rao") for v in m.values() if v],
        "first_run_s": first["timings"]["total_s"], "first_run_archive_reads": first["archive_reads"]["live"],
        "cached_run_s": w["timings"]["total_s"],
        "reproduce": w["reproduce"],
    }


def sn34() -> dict:
    w, first, f = why_case("sn34-uid86")
    a = w["attribution"][0]
    top = w["minimal_set"]["steps"][0]
    stake = next(s["stake_share_E2"] for s in w["singles"] if s["input"] == ["row", a["validator"]])
    m = w["match"]
    out = case_common(w, first, f)
    out.update({
        "n": m["E2"]["uids"],
        "inc_e1_u16": w["pay"]["E1"]["chain_u16"], "inc_e2_u16": w["pay"]["E2"]["chain_u16"],
        "pay_e1_rao": w["pay"]["E1"]["chain_rao"], "pay_e2_rao": w["pay"]["E2"]["chain_rao"],
        "e1_utc": ts(w["epochs"]["E1"]),
        "e2_utc": ts(w["epochs"]["E2"]),
        "bisect_probes": w["bisect"]["n_probes"],
        "bisect_from": w["bisect"]["from"], "bisect_to": w["bisect"]["to"],
        "replay_uids_differ": f"{m['E1']['uids'] - m['E1']['uids_equal']} of {m['E1']['uids']} at E1, "
                              f"{m['E2']['uids'] - m['E2']['uids_equal']} of {m['E2']['uids']} at E2",
        "cause_validator_uid": a["validator"], "cause_hotkey": a["hotkey"],
        "cause_stake_pct": pct(stake), "cause_kind": a["kind"],
        "reveal_block": a["row_change_block"], "reveal_utc": ts(a["row_change_block"]),
        "commit_blocks": [x for c in a["commits_consumed"] for x in c["extrinsics"]],
        "weight_on_uid_u16_before_after": a["w_on_uid_u16_before_after"],
        "zero_line": int(w["who_weights"]["src"]["clipped"].split(":")[1]),
        "consensus_line": int(w["who_weights"]["src"]["consensus"].split(":")[1]),
        "stake_weighting_uid_pct": pct(w["who_weights"]["stake_weighting_uid"]),
        "restored_u16": top["u16"], "restored_pct": pct(top["restored"]), "restored_rao": top["rao"],
        "same_as_weight_history": w["weight_history_reading"]["same_as_replay_top"],
    })
    return out


def set_case(name: str) -> dict:
    w, first, f = why_case(name)
    out = case_common(w, first, f)
    ms = w["minimal_set"]
    out.update({
        "inc_e1_u16": w["pay"]["E1"]["chain_u16"], "inc_e2_u16": w["pay"]["E2"]["chain_u16"],
        "e2_utc": ts(w["epochs"]["E2"]),
        "best_single_pct": pct(max(s["restored"] for s in w["singles"])),
        "set_size": ms["size"], "set_restored_pct": pct(ms["restored"]),
        "set": [{"validator": a["validator"], "kind": a["kind"], "block": a["row_change_block"],
                 "extrinsics": a.get("extrinsics") or [x for c in a.get("commits_consumed") or [] for x in c["extrinsics"]],
                 "alone_pct": pct(next(s["restored"] for s in w["singles"] if s["input"] == ["row", a["validator"]]))}
                for a in w["attribution"]],
        "last_step_alternatives": [s["input"][1] for s in ms.get("last_step_alternatives") or []],
        "weight_history_names": w["weight_history_reading"]["validator"],
        "weight_history_restored_pct": pct(w["weight_history_reading"]["restored"]),
    })
    return out


def linear_share(w: dict, uid: int) -> float:
    """What a weight-history reading gives one validator: its stake x drop in normalised weight on the UID, as a share of all such drops."""
    drops = {s["validator"]: s["stake_share_E2"] * max(0.0, s["w_uid_E1"] - s["w_uid_E2"])
             for s in w["singles"] if s["input"][0] == "row"}
    return drops[uid] / sum(drops.values())


def sn50() -> dict:
    w, first, f = why_case("sn50-uid125")
    fi = PROOF / "issue-365.json"
    iss = load(fi)
    ww = w["who_weights"]
    tops = ww["top_validators"]
    k = 0
    acc = 0.0
    for t in tops:  # the validators that the verdict names: none ever weighted the UID
        if str(t["uid"]) not in (ww.get("history") or {}):
            break
        k += 1
        acc += t["stake_share"]
    hist = ww["history"]
    out = case_common(w, first, f)
    out["source"] = out["source"] + [rel(fi)]
    hk_change = next(c for c in w["checks"] if c["code"] == "a")
    out.update({
        "issue_number": iss["number"], "issue_url": iss["html_url"], "issue_title": iss["title"],
        "issue_date": iss["created_at"][:10],
        "epoch": w["epochs"]["E2"], "epoch_utc": ts(w["epochs"]["E2"]),
        "registered_at": w["registered_at"], "registered_utc": ts(w["registered_at"]),
        "hotkey_changed": "changed hands" in hk_change["text"],
        "top_validators": k, "top_stake_pct": pct(acc),
        "top_validator_uids": [t["uid"] for t in tops[:k]],
        "weighted_uids": sorted({t["n_weighted"] for t in tops[:k]}),
        "sampled_blocks": len(next(iter(hist.values()))["sampled_blocks"]),
        "ever_weighted": any(h["weighted_you_at"] for h in hist.values()),
        "active_validators": ww["active_validators"],
    })
    if len(out["weighted_uids"]) == 1:
        out["weighted_uids"] = out["weighted_uids"][0]
    return out


def sn83() -> dict:
    w, first, f = why_case("sn83-uid154")
    ww = w["who_weights"]
    out = case_common(w, first, f)
    out.update({
        "epoch": w["epochs"]["E2"], "epoch_utc": ts(w["epochs"]["E2"]),
        "validators_weighting_uid": len(ww["validators_weighting_uid"]),
        "stake_weighting_uid_pct": pct(ww["stake_weighting_uid"]),
        "kappa_pct": pct(ww["kappa"]),
        "consensus_line": int(ww["src"]["consensus"].split(":")[1]),
        "zero_line": int(ww["src"]["clipped"].split(":")[1]),
    })
    return out


# ---------------------------------------------------------------- yuma diff (runtime / PR diff)
def diff_one(f: Path) -> dict:
    d = load(f)
    s = d["summary"]
    return {
        "source": rel(f),
        "base": d["base"]["label"], "head": d["head"]["label"],
        "base_spec": d["base"].get("spec_version"), "head_spec": d["head"].get("spec_version"),
        "subnets": s["subnets"], "subnets_changed": s["subnets_changed"], "epochs": s["epochs"],
        "uids_replayed": s["uids_replayed"], "uid_epochs_changed": s["uid_epochs_changed"],
        "max_uid_change_rao": s["max_uid_change_rao"], "total_change_rao": s["total_change_rao"],
        "total_change_alpha": round(s["total_change_rao"] / 1e9, 3),
        "miners_change_rao": s["miners_change_rao"], "validators_change_rao": s["validators_change_rao"],
        "base_matches_chain": s["base_matches_chain"], "head_matches_chain": s["head_matches_chain"],
        "replay_seconds": d.get("replay_seconds"),
        "base_build_seconds": d["base"].get("build_seconds"), "head_build_seconds": d["head"].get("build_seconds"),
    }


def diff() -> dict:
    out = {k: diff_one(PROOF / "diff" / f"{k}.json") for k in ("v501-v502", "v479-v501", "v481-v482")}
    ck = PROOF / "diff" / "v481-v482-check.json"
    c = load(ck)
    out["v481-v482"]["equals_chain_shortfall"] = frac(sum(r["equal"] for r in c["rows"]), len(c["rows"]))
    out["v481-v482"]["source"] = [out["v481-v482"]["source"], rel(ck)]
    a = PROOF / "diff" / "action-v501-v502"
    act = diff_one(a / "yuma-diff.json")
    steps = (a / "act-steps.txt").read_text()
    act["source"] = [act["source"], rel(a / "act-steps.txt"), rel(a / "outputs.txt")]
    act["all_steps_succeeded"] = "Failure" not in steps and steps.count("Success") > 0
    act["outputs"] = (a / "outputs.txt").read_text().split()[0]
    out["action-v501-v502"] = act
    return out


# ---------------------------------------------------------------- runtime 481 window (chain only, every epoch)
def rt481() -> dict:
    fs, ft = PROOF / "rt481" / "sweep.json", ROOT / "native" / "spec_tags.json"
    sweep = load(fs)
    rng = next(r for r in load(ft)["ranges"] if r["spec"] == 481)
    first, last = rng["first_block"], rng["last_block"]
    under = over = 0
    affected = 0
    for r in sweep:
        if r["miner_paid"] in (None, 0):
            continue
        dlt = r["miner_funded"] - r["miner_paid"]
        if abs(dlt) >= 1e6:  # 0.001 alpha
            affected += 1
        if dlt > 0:
            under += dlt
        else:
            over += -dlt
    return {
        "source": [rel(fs), rel(ft), rel(PROOF / "block-timestamps.json")],
        "script": "scripts/rt481_sweep.py",   # writes sweep.json from the archive; --check compares row by row
        "spec": 481, "first_block": first, "last_block": last, "blocks": last - first + 1,
        "first_utc": ts(first), "last_utc": ts(last),
        "days": round(days_between(first, last), 1),
        "subnets": len({r["netuid"] for r in sweep}), "netuids": sorted({r["netuid"] for r in sweep}),
        "epochs": len(sweep), "epochs_affected": affected,
        "underpaid_alpha": round(under / 1e9, 1), "underpaid_rao": under,
        "overpaid_alpha": round(over / 1e9, 1), "overpaid_rao": over,
    }


# ---------------------------------------------------------------- hosted page: drop index and stored verdicts
def index() -> dict:
    f = ROOT / "data" / "index" / "meta.json"
    m = load(f)
    return {
        "source": rel(f), "subnets": m["subnets"], "points": m["points"],
        "first_point": m["first_point"], "last_point": m["last_point"],
        "drops": len(m["drops"]), "rule": m["rule"],
        "first_utc": ts(m["first_point"]), "last_utc": ts(m["last_point"]),
        "days": round(days_between(m["first_point"], m["last_point"]), 1),
    }


def whys() -> dict:
    fs = sorted(glob.glob(str(ROOT / "data" / "whys" / "*.json")))
    cls: dict[str, int] = {}
    exact = native_n = 0
    subnets = set()
    for p in fs:
        w = json.loads(Path(p).read_text())
        c = (w.get("verdict") or {}).get("class")
        cls[c] = cls.get(c, 0) + 1
        subnets.add(w.get("netuid"))
        m = (w.get("match") or {}).get("E2") or {}
        exact += bool(m.get("exact"))
        native_n += m.get("engine") == "native"
    return {"source": "data/whys/*.json", "n": len(fs), "subnets": len(subnets), "exact_e2": exact,
            "native": native_n, "classes": dict(sorted(cls.items(), key=lambda kv: -kv[1]))}


# ---------------------------------------------------------------- speed: full verdict (hosted) and first read (CLI)
def speed() -> dict:
    f2, f3 = PROOF / "speed" / "timing-r2.json", PROOF / "speed" / "timing-r3.json"
    r2, r3 = load(f2), load(f3)
    a = r2["after"]
    ok = sorted(c["wall_s"] for c in r3["cases"] if c["ok"])
    q = lambda p: ok[min(len(ok) - 1, int(round(p * (len(ok) - 1))))]
    return {
        "source": [rel(f2), rel(f3)],
        "full_n": a["n"], "full_done": a["done"], "full_p50_s": a["p50_s"], "full_p90_s": a["p90_s"],
        "full_min_s": a["min_s"], "full_max_s": a["max_s"], "full_where": r2["app"],
        "first_n": len(r3["cases"]), "first_ok": len(ok), "first_p50_s": q(.5), "first_p90_s": q(.9),
        "first_min_s": ok[0], "first_max_s": ok[-1], "first_under_20s": sum(1 for x in ok if x <= 20),
        "first_drop_found": sum(1 for c in r3["cases"] if c.get("drop_matches_index")),
        "first_where": r3["where"],
    }


def runners() -> dict:
    f = ROOT / "native" / "runners.json"
    m = load(f)
    rs = m["runners"]
    return {"source": rel(f), "n": len(rs), "tags": sorted(rs), "release": m["release"], "repo": m["repo"],
            "gz_mb_min": round(min(r["gz_bytes"] for r in rs.values()) / 1e6, 1),
            "gz_mb_max": round(max(r["gz_bytes"] for r in rs.values()) / 1e6, 1), "min_glibc": m["min_glibc"]}


def ghost_case(stem: str) -> dict:
    f = ROOT / "data" / "whys" / f"{stem}.json"
    w = load(f)
    g = w["validator_ghost"]["ghosts"][-1]
    assert w["verdict"]["class"] == "ghost_commit_validator"
    return {"source": rel(f), "netuid": w["netuid"], "uid": w["uid"], "epoch": w["epochs"]["E2"], "class": w["verdict"]["class"],
            "newest_row_live_blocks": g["newest_row_live_blocks"], "newest_commit_block": g["newest_commit_block"],
            "older_commit_block": g["older_commit_block"], "overwritten_at": g["overwritten_at"],
            "newest_round": g["newest_round"], "older_round": g["older_round"]}


def crmask_case(stem: str) -> dict:
    f = ROOT / "data" / "whys" / f"{stem}.json"
    w = load(f)
    assert w["verdict"]["class"] == "commit_reveal_mask"
    m = w["who_weights"]["cr_masked"]
    e2 = w["match"]["E2"]
    return {"source": rel(f), "netuid": w["netuid"], "uid": w["uid"], "epoch": w["epochs"]["E2"], "class": w["verdict"]["class"],
            "registered_at": w["registered_at"], "masked_validators": len(m),
            "masked_stake_pct": pct(sum(v["stake_share"] for v in m)), "match": match_str(e2)}


def validators() -> dict:
    """Verdicts on validator UIDs (dividends): every bundled one, with its dividends, cause and chain match."""
    out = []
    for p in sorted(glob.glob(str(ROOT / "data" / "whys" / "*.json"))):
        w = json.loads(Path(p).read_text())
        if w.get("role") != "validator":
            continue
        pay, v = w.get("pay") or {}, w.get("verdict") or {}
        s0 = (w.get("singles") or [None])[0]
        out.append({"source": rel(Path(p)), "netuid": w["netuid"], "uid": w["uid"], "epoch": w["epochs"]["E2"], "class": v.get("class"),
                    "dividends_u16": [(pay.get("E1") or {}).get("chain_u16"), (pay.get("E2") or {}).get("chain_u16")],
                    "top_input": s0["input"] if s0 else None, "top_restored_pct": pct(s0["restored"]) if s0 else None,
                    "match_e2": match_str((w.get("match") or {}).get("E2")), "match_e1": match_str((w.get("match") or {}).get("E1"))})
    return {"source": "data/whys/*.json (role: validator)", "n": len(out), "cases": out}


def why_summary(cases: dict) -> dict:
    fr = [c["first_run_s"] for c in cases.values()]
    cr = [c["cached_run_s"] for c in cases.values()]
    return {"source": [c["source"][0] for c in cases.values()], "cases": len(cases),
            "exact": sum(c["exact"] for c in cases.values()),
            "first_run_s_min": min(fr), "first_run_s_max": max(fr), "first_run_s_median": statistics.median(fr),
            "cached_run_s_max": max(cr)}


def main() -> None:
    nb = ROOT / "numbers.json"
    old = load(nb) if nb.exists() else {}
    out = {k: v for k, v in old.items() if k not in OWN and k not in ("debugger_generated_at",)}
    b, d = baseline()
    s9 = set_case("sn9-uid171")
    w9, _, f9 = why_case("sn9-uid171")
    d["linear_sn9"] = f"{pct(linear_share(w9, s9['set'][0]['validator']))}% vs {s9['set'][0]['alone_pct']}%"
    d["linear_sn9_source"] = rel(f9)
    cases = {"sn34": sn34(), "sn17": set_case("sn17-uid43"), "sn9": s9, "sn50": sn50(), "sn83": sn83()}
    out.update({
        "debugger_generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "native": native(), "baseline": b, "drops": d, "why": why_summary(cases), **cases,
        "diff": diff(), "rt481": rt481(), "index": index(), "whys": whys(),
        "speed": speed(), "runners": runners(), "sn54": ghost_case("54_59_9690173"), "sn21": ghost_case("21_64_9692366"),
        "sn13": crmask_case("13_170_9697774"), "validators": validators(),
        "links": {"source": [rel(PROOF / "issue-365.json"), rel(PROOF / "subtensor-refs.json")],
                  **{k: v for k, v in load(PROOF / "subtensor-refs.json").items() if k in ("tags", "pr_3269", "fix_commit", "fix_commit_in_v481_to_v482")}},
    })
    nb.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    print(f"wrote {rel(nb)}: {len(OWN)} sections from data/proof, data/whys, data/index; kept {len(old.keys() - set(OWN) - {'debugger_generated_at'})} Yuma Replay sections")


if __name__ == "__main__":
    main()
