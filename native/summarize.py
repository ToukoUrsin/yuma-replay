"""Merge validation results into native-validation.json (rows + summary) and write VALIDATION.md.
usage: python summarize.py OUT.json VALIDATION.md RESULT.json
RESULT.json: the merged sweep from validate.py --all (or --rereplay), one latest epoch per subnet.
Regenerate everything (on a drun machine; ~40 min, most of it waiting for epochs to come into the lite window):
  python native/validate.py --all --at latest BIN_DIR results/w.json && python native/summarize.py native-validation.json native/VALIDATION.md results/w.json"""
import json, statistics, sys
from pathlib import Path

out_json, out_md, src = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
res = json.loads(src.read_text())
# --previous OLD.json: carry the older-spec summary (v498/v499/v501 epochs) of an earlier run
prev = json.loads(Path(sys.argv[sys.argv.index("--previous") + 1]).read_text()) if "--previous" in sys.argv else {}
BT = chr(96)


def slim(s):
    c, f = s.get("compare") or {}, s.get("flags") or {}
    ev, maps = c.get("events", {}), c.get("maps", {})
    bx = s.get("budgets_exact") or {}
    cx = s.get("compare_exact_budgets") or c
    return {"netuid": s["netuid"], "epoch_block": s.get("epoch_block"), "spec": s.get("spec"), "runner_tag": s.get("tag"),
            "commit_reveal": f.get("commit_reveal"), "yuma3": f.get("yuma3"), "liquid_alpha": f.get("liquid_alpha"),
            "mech_count": f.get("mech_count"), "n": f.get("n"), "revealed_uids_at_E": s.get("revealed_uids_at_E"),
            "uids_equal": sum(e.get("uids_equal", 0) for e in ev.values()) if ev else None,
            "uids_total": sum(e.get("uids", 0) for e in ev.values()) if ev else None,
            "payout_sum_chain_rao": sum(e.get("sum_chain", 0) for e in ev.values()) if ev else None,
            "vectors_equal": c.get("vectors_equal"), "vectors_total": c.get("vectors_total"),
            "bonds_rows_total": sum(max(m["rows_chain"], m["rows_replay"]) for m in maps.values()) if maps else None,
            "bonds_rows_equal": sum(max(m["rows_chain"], m["rows_replay"]) - m["rows_differ"] for m in maps.values()) if maps else None,
            "payouts_equal": c.get("payouts_equal"),
            # three budget derivations: exact (coinbase recomputed, no pin), as dumped (Pending(E-1) + increment of E+1),
            # and as dumped with the -3..+3 rao pin
            "byte_exact_exact_budgets": s.get("byte_exact_exact_budgets"),
            "byte_exact_dumped_budgets": s.get("byte_exact_unadjusted_budgets"),
            "byte_exact_pinned": s.get("byte_exact"), "pin_rao": s.get("budget_delta_rao"),
            # fields scripts/numbers.py reads: byte_exact = exact budgets, no pin (so no row carries a pin)
            "byte_exact": s.get("byte_exact_exact_budgets"), "budget_pin_rao": 0,
            "bonds_equal": bool(maps) and all(m["rows_differ"] == 0 for m in maps.values()),
            "exact_budget_delta_vs_dumped": bx.get("delta_vs_dumped"), "exact_budget_model_check": bx.get("model_check_equal"),
            "exact_budget_why_missing": bx.get("why") or s.get("budgets_exact_error"),
            "replay_epoch_ms": s.get("replay_epoch_ms"), "replay_wall_ms": s.get("replay_wall_ms"),
            "dump_seconds": s.get("dump_seconds"), "rpc_calls": s.get("rpc_calls"), "read_from": s.get("read_from"),
            "skipped": s.get("skipped"), "error": s.get("error"), "retry_of": s.get("retry_of"),
            "mismatch": None if s.get("byte_exact_exact_budgets") or not cx else {
                "vectors": {k: v for k, v in cx.get("vectors", {}).items() if not v["bytes_equal"]},
                "bonds": {k: v for k, v in cx.get("maps", {}).items() if v["rows_differ"]},
                "events": {k: v for k, v in cx.get("events", {}).items() if not (v.get("present") and v["uids_equal"] == v["uids"])}}}


R = sorted((slim(s) for s in res["subnets"]), key=lambda r: r["netuid"])
ran = [r for r in R if r["byte_exact_pinned"] is not None]
excluded = {int(k): v for k, v in res.get("excluded", {}).items()}
cnt = lambda xs, k="byte_exact_exact_budgets": {"exact": sum(1 for r in xs if r[k]), "replayed": len(xs)}
med = lambda xs: round(statistics.median(xs), 3) if xs else None
total = res.get("included_total") or len(R)
specs = sorted({r["spec"] for r in ran if r["spec"]})
summ = {"current_spec": max(specs) if specs else None, "current_spec_subnets": cnt([r for r in ran if r["spec"] == (max(specs) if specs else None)]),
        "older_specs": (prev.get("summary") or {}).get("older_specs", {}),
        "older_specs_note": "from the previous run (" + str(prev.get("format")) + ", budgets with the E+1 derivation and pin)" if prev else None,
        "head_at_start": res.get("head_at_start"), "netuids_on_chain": len(res.get("subnet_flags_at_head", {})),
        "subnets_with_recent_yuma_epoch": total, "replayed": len(ran),
        "byte_exact_exact_budgets": cnt(ran), "byte_exact_dumped_budgets_unpinned": cnt(ran, "byte_exact_dumped_budgets"),
        "byte_exact_with_pin": cnt(ran, "byte_exact_pinned"),
        "pinned_rows": [{"netuid": r["netuid"], "pin_rao": r["pin_rao"]} for r in ran if r["pin_rao"]],
        "exact_budget_model_check_equal": sum(1 for r in ran if r["exact_budget_model_check"]),
        "commit_reveal": cnt([r for r in ran if r["commit_reveal"]]), "yuma3": cnt([r for r in ran if r["yuma3"]]),
        "multi_mechanism": cnt([r for r in ran if (r["mech_count"] or 1) > 1]), "liquid_alpha": cnt([r for r in ran if r["liquid_alpha"]]),
        "not_exact": [r["netuid"] for r in ran if not r["byte_exact_exact_budgets"]],
        "failed": [{"netuid": r["netuid"], "reason": (r["error"] or r["skipped"] or "")[:200]} for r in R if r["byte_exact_pinned"] is None],
        "excluded": {str(k): v for k, v in sorted(excluded.items())},
        "uids_equal": sum(r["uids_equal"] or 0 for r in ran), "uids_total": sum(r["uids_total"] or 0 for r in ran),
        "bonds_rows_equal": sum(r["bonds_rows_equal"] or 0 for r in ran), "bonds_rows_total": sum(r["bonds_rows_total"] or 0 for r in ran),
        "read_from_lite": sum(1 for r in ran if r["read_from"] == "lite"),
        "replay_epoch_ms_median": med([r["replay_epoch_ms"] for r in ran]), "replay_epoch_ms_max": max((r["replay_epoch_ms"] for r in ran), default=None),
        "replay_wall_ms_median": med([r["replay_wall_ms"] for r in ran]),
        "dump_seconds_median": med([r["dump_seconds"] for r in ran if r["dump_seconds"]])}
out_json.write_text(json.dumps({"format": "yuma-native-validation/3", "source": str(src), "shards": res.get("shards"),
                                "summary": summ, "rows": R}, indent=1, default=str))

f = lambda c: f"{c['exact']}/{c['replayed']}"
yn = lambda b: "Y" if b else ""
pin_s = lambda p: f"{p:+d}" if p else "0"
code = lambda s: BT + s + BT
ex = summ["byte_exact_exact_budgets"]
by_spec = {}
for r in ran:
    by_spec.setdefault(r["spec"], []).append(r["netuid"])
spec_txt = "; ".join(f"spec {sp} at tag {[r['runner_tag'] for r in ran if r['spec'] == sp][0]} for "
                     + (f"{len(ns)} epochs" if len(ns) > 3 else ", ".join(f"SN{n}" for n in ns))
                     for sp, ns in sorted(by_spec.items(), reverse=True))
L = ["# Native engine validation (finney)\n",
     f"Every finney subnet that ran a Yuma epoch in the last two days, as of block {summ['head_at_start']:,}: its latest epoch read "
     "from chain storage, replayed by subtensor's own epoch code built at the git tag of the runtime that executed the epoch "
     f"block ({spec_txt}; the spec column below gives each row's), and compared with what the chain stored at that block. No sampling: the subnet list is every "
     f"netuid in {code('NetworksAdded')}, minus the exclusions listed below with their reason.\n",
     "Regenerate (on a drun machine, not the shared box; about 40 min, mostly waiting for each subnet's next epoch to come into "
     "the lite endpoint's state window):\n",
     BT * 3 + "\npython native/validate.py --all --at latest BIN_DIR results/w.json [--shard I/K]\n"
     "python native/validate.py --rereplay BIN_DIR results/all.json results/*/w.json   # merge shards (replays the saved dumps)\n"
     "python native/validate.py --retry-failed BIN_DIR results/all.json results/retry/all.json   # failed dumps again, same epoch block\n"
     "python native/validate.py --retry-lite BIN_DIR results/retry/all.json results/retry2/all.json --deadline 30   # still failing: next epoch, lite endpoint\n"
     "python native/summarize.py native-validation.json native/VALIDATION.md results/retry2/all.json\n" + BT * 3 + "\n",
     "## Result\n",
     "| Set | Byte-exact / replayed |", "|---|---|",
     f"| **All subnets with a Yuma epoch in the last 2 days** | **{f(ex)}** ({total} after exclusions"
     + (f"; not replayed: {', '.join('SN' + str(x['netuid']) for x in summ['failed'])}" if summ["failed"] else "") + ") |",
     f"| Commit-reveal | {f(summ['commit_reveal'])} |", f"| Yuma3 | {f(summ['yuma3'])} |",
     f"| Multi-mechanism | {f(summ['multi_mechanism'])} |", f"| Liquid alpha | {f(summ['liquid_alpha'])} |",
     "",
     f"Byte-exact here uses the budgets computed from storage with **no pin** (below). For comparison: the earlier budget "
     f"derivation (block E+1's increment standing in for block E's) gives {f(summ['byte_exact_dumped_budgets_unpinned'])} "
     f"unpinned and {f(summ['byte_exact_with_pin'])} with a -3..+3 rao pin ({len(summ['pinned_rows'])} rows needed one: "
     + (", ".join(f"SN{p['netuid']} {p['pin_rao']:+d}" for p in summ["pinned_rows"]) or "none") + ").\n",
     f"Miner payouts: {summ['uids_equal']}/{summ['uids_total']} UID payouts equal to the rao ({code('IncentiveAlphaEmittedToMiners')} at E). "
     f"Bonds: {summ['bonds_rows_equal']}/{summ['bonds_rows_total']} rows identical. "
     f"Read from the finney lite endpoint: {summ['read_from_lite']} of {len(ran)} epochs (the rest from the archive). "
     f"Replay time (epoch only): median {summ['replay_epoch_ms_median']} ms, max {summ['replay_epoch_ms_max']} ms; whole runner "
     f"process median {summ['replay_wall_ms_median']} ms. Dump median {summ['dump_seconds_median']} s.\n"]
import re
retried = [r for r in R if r.get("retry_of") and r["byte_exact_pinned"] is not None]
if retried:
    def _orig(r):
        m = re.search(r"block (\d+) not produced yet", r["retry_of"] or "")
        return int(m.group(1)) - 1 if m else None
    same = [r for r in retried if _orig(r) == r["epoch_block"]]
    nxt = [r for r in retried if _orig(r) != r["epoch_block"]]
    L.append(f"Retried: the sweep's dump of {len(retried)} subnets failed because the public archive lagged behind the lite endpoint "
             "and could not serve block E+1 yet. Dumped again later: "
             + "; ".join(([", ".join(f"SN{r['netuid']}" for r in same) + " at the same epoch block"] if same else [])
                         + ([", ".join(f"SN{r['netuid']} (E {r['epoch_block']:,}, was {_orig(r):,})" for r in nxt)
                             + " at their next epoch, read from the lite endpoint once it came into its state window"] if nxt else []))
             + ". The per-subnet table shows the epoch block each row ran.\n")
if summ["failed"]:
    L.append("Not replayed: " + "; ".join(f"SN{x['netuid']}: {x['reason']}" for x in summ["failed"]) + "\n")
L += ["## Excluded netuids\n", "| netuid | reason |", "|---|---|"]
L += [f"| {k} | {v} |" for k, v in sorted(excluded.items())]
L += ["\n## Budgets: where the 1 rao came from, and the exact derivation\n",
      f"The epoch at block E is handed {code('PendingServerEmission')}, {code('PendingValidatorEmission')} and {code('PendingRootAlphaDivs')} as "
      f"{code('drain_pending')} reads them in block E, i.e. Pending(E-1) plus block E's own increment, added just before by "
      f"{code('emit_to_subnets')} (run_coinbase.rs). The chain stores the totals only after the drain (0 at E), so block E's increment "
      "is in no storage item. The first dumper used block E+1's increment instead. The miner increment is the same every block "
      "(floor(alpha_out x miner share)), but the validator / root split is not: root's share is "
      "min(V0 x root_proportion, validator share) with root_proportion = root TAO x TaoWeight / (root TAO x TaoWeight + "
      "alpha issuance), recomputed from live state each block, and the two pools are floored separately "
      "(floor(x - r) + floor(r) is floor(x) or floor(x) - 1). The alpha issuance moves every block, so block E's root "
      "increment differs from block E+1's by a few to a few hundred rao, and the validator+root sum (what a single-mechanism epoch "
      "sees) by 0 or 1 rao. That was the +-1 rao pin.\n",
      f"{code('native.budgets_exact')} now recomputes block E's increment the way the chain does: alpha_out = {code('SubnetAlphaOutEmission(E)')}, "
      f"the subnet's {code('SubnetEmissionWeights')}, and the alpha issuance at that point of on_initialize = {code('SubnetAlphaIn(E-1) + SubnetAlphaOut(E-1)')} "
      f"+ this block's injection ({code('SubnetAlphaInEmission(E) + BalancerAlphaReservoir(E)')}, which equals reservoir(E-1) + alpha "
      f"injected) + alpha_out - its recycle slot; root TAO {code('SubnetTAO[0]')} and {code('TaoWeight')} at E-1; all in U96F32 fixed "
      "point as substrate_fixed computes it. The same formula is checked on blocks E-1 and E+1 of every dump, where the chain's "
      f"per-block increments are known pool by pool: it reproduces all three pools exactly in {summ['exact_budget_model_check_equal']} of "
      f"{len(ran)} dumps. ({code('RootProp(E)')} cannot stand in for block E: it is written after the epoch, which recycles alpha.)\n",
      "## Per subnet\n",
      "| SN | epoch block | spec | n | CR | Y3 | LA | mech | revealed at E | payouts UIDs equal / total | vectors equal | Bonds rows equal | byte-exact (no pin) | old derivation: pin needed (rao) | epoch ms | read from |",
      "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
for r in R:
    if r["byte_exact_pinned"] is None:
        L.append(f"| {r['netuid']} | {r['epoch_block'] or ''} | | | | | | | | | | | not replayed: {(r['error'] or r['skipped'] or '')[:90]} | | | |"); continue
    L.append(f"| {r['netuid']} | {r['epoch_block']} | {r['spec']} | {r['n']} | {yn(r['commit_reveal'])} | {yn(r['yuma3'])} | {yn(r['liquid_alpha'])} | "
             f"{r['mech_count']} | {r['revealed_uids_at_E']} | {r['uids_equal']}/{r['uids_total']} | {r['vectors_equal']}/{r['vectors_total']} | "
             f"{r['bonds_rows_equal']}/{r['bonds_rows_total']} | {'**yes**' if r['byte_exact_exact_budgets'] else ('NO' if r['byte_exact_exact_budgets'] is False else 'n/a')} | "
             f"{pin_s(r['pin_rao']) if r['byte_exact_pinned'] else 'not exact'} | {r['replay_epoch_ms']} | {r['read_from'] or ''} |")
L.append("\n## Mismatches (no pin)\n")
bad = [r for r in ran if not r["byte_exact_exact_budgets"]]
L.append("None." if not bad else "")
for r in bad:
    m = r["mismatch"] or {}
    parts = [f"{k}: {v.get('entries_differ')} entries differ (max off {v.get('max_abs_off')})" for k, v in m.get("vectors", {}).items()]
    parts += [f"{k}: {v['rows_differ']} rows differ (UIDs {v['first_differ_uids']})" for k, v in m.get("bonds", {}).items()]
    parts += [f"payouts mech {k}: {v.get('uids_equal')}/{v.get('uids')} UIDs equal" for k, v in m.get("events", {}).items()]
    why = r["exact_budget_why_missing"]
    L.append(f"- SN{r['netuid']} (E {r['epoch_block']}): " + "; ".join(parts) + (f" exact budget unavailable: {why}" if why else "")
             + (f"; with the old derivation + pin {r['pin_rao']:+d}: byte-exact" if r["byte_exact_pinned"] else ""))
L += ["\n## Limits\n",
      f"- One epoch per subnet (the latest at dump time): {spec_txt}. Older runtimes: runners for 21 tags are built "
      f"({code('runners.json')}); the previous run replayed 13 epochs at specs 498/499/501 byte-exact (git history of this file, commit 0cb3aed).",
      "- The replay reads storage at E-1 (plus the commit-reveal state after the reveal in block E) and replays the epoch only; "
      "the rest of block E (coinbase, swaps, other subnets) is not replayed, only the budget formula above.",
      "- The exact budget assumes nothing in block E's on_initialize before " + code("emit_to_subnets") + " moves the subnet's alpha "
      "issuance or root TAO, and that no extrinsic in block E changes " + code("BalancerAlphaReservoir") + "; the E-1 / E+1 model check "
      "tests the same formula on the neighbouring blocks.\n"]
out_md.write_text("\n".join(L) + "\n")
print(json.dumps({k: v for k, v in summ.items() if k not in ("excluded",)}, default=str)[:2500])
