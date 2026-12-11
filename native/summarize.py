"""Merge validation results into native-validation.json (rows + summary) and write VALIDATION.md.
usage: python summarize.py OUT.json VALIDATION.md RESULT.json... [--dumps DIR...]
RESULT.json: validate.py batch files ({"subnets": [...]}) or single oldspec rows ({"netuid": ...})."""
import gzip, json, statistics, sys
from pathlib import Path

args = sys.argv[1:]
out_json, out_md = Path(args[0]), Path(args[1])
srcs = [Path(a) for a in args[2:]]
rows, batches = [], []
for p in srcs:
    r = json.loads(p.read_text())
    if "subnets" in r:
        batches.append({k: r.get(k) for k in ("runner", "tag", "head_at_start", "started", "finished")} | {"file": str(p)})
        for s in r["subnets"]:
            s.setdefault("tag", r.get("tag")); s["batch_file"] = str(p); rows.append(s)
    else:
        r["batch_file"] = str(p); rows.append(r)
# where each dump was read from (lite endpoint or archive)
for s in rows:
    if "epoch_block" in s:
        bf = Path(s["batch_file"]).parent
        for dp in [*bf.glob(f"**/sn{s['netuid']}_{s['epoch_block']}.json.gz"), *bf.parent.glob(f"sn{s['netuid']}_{s['epoch_block']}.json.gz")]:
            try:
                with gzip.open(dp, "rt") as f: d = json.load(f)
                s["read_from"] = "lite" if "entrypoint" in d.get("url", "") else "archive"; s["dump_file"] = str(dp)
            except Exception: pass
            break

def slim(s):
    c, f = s.get("compare") or {}, s.get("flags") or {}
    ev = c.get("events", {})
    return {"netuid": s["netuid"], "epoch_block": s.get("epoch_block"), "spec": s.get("spec"), "runner_tag": s.get("tag"),
            "commit_reveal": f.get("commit_reveal"), "yuma3": f.get("yuma3"), "liquid_alpha": f.get("liquid_alpha"),
            "mech_count": f.get("mech_count"), "n": f.get("n"), "revealed_uids_at_E": s.get("revealed_uids_at_E"),
            "uids_equal": sum(e.get("uids_equal", 0) for e in ev.values()) if ev else None,
            "uids_total": sum(e.get("uids", 0) for e in ev.values()) if ev else None,
            "payout_sum_chain_rao": sum(e.get("sum_chain", 0) for e in ev.values()) if ev else None,
            "payout_sum_replay_rao": sum(e.get("sum_replay", 0) for e in ev.values()) if ev else None,
            "vectors_equal": c.get("vectors_equal"), "vectors_total": c.get("vectors_total"),
            "bonds_equal": c.get("bonds_equal"), "payouts_equal": c.get("payouts_equal"), "byte_exact": s.get("byte_exact"),
            "byte_exact_unpinned": s.get("byte_exact_unadjusted_budgets"), "budget_pin_rao": s.get("budget_delta_rao"),
            "replay_epoch_ms": s.get("replay_epoch_ms"), "replay_wall_ms": s.get("replay_wall_ms"),
            "dump_seconds": s.get("dump_seconds"), "rpc_calls": s.get("rpc_calls"), "read_from": s.get("read_from"),
            "skipped": s.get("skipped"), "error": s.get("error"),
            "mismatch": None if s.get("byte_exact") or not c else {
                "vectors": {k: v for k, v in c["vectors"].items() if not v["bytes_equal"]},
                "bonds": {k: v for k, v in c["maps"].items() if v["rows_differ"]},
                "events": {k: v for k, v in ev.items() if not (v.get("present") and v["uids_equal"] == v["uids"])}}}

R = [slim(s) for s in rows]
# a later replay of the same subnet epoch with the same runner (a later RESULT.json on the command line, e.g. a re-dump with a
# fixed dumper) supersedes the earlier one
last = {}
for i, r in enumerate(R):
    if r["byte_exact"] is not None: last[(r["netuid"], r["epoch_block"], r["runner_tag"])] = i
R = [r for i, r in enumerate(R) if r["byte_exact"] is None or last[(r["netuid"], r["epoch_block"], r["runner_tag"])] == i]
# a skipped / failed row is superseded by a replay of the same subnet at the same epoch or with the same runner (a retry)
done = [r for r in R if r["byte_exact"] is not None]
R = done + [r for r in R if r["byte_exact"] is None and not any(
    x["netuid"] == r["netuid"] and (x["epoch_block"] == r["epoch_block"] or x["runner_tag"] == r["runner_tag"]) for x in done)]
R = sorted(R, key=lambda r: (-(r["spec"] or 0), r["netuid"], r["epoch_block"] or 0))
ran = [r for r in R if r["byte_exact"] is not None]
cur = max((r["spec"] for r in ran), default=None)
cur_ran = [r for r in ran if r["spec"] == cur]
cnt = lambda xs: {"exact": sum(1 for r in xs if r["byte_exact"]), "replayed": len(xs)}
med = lambda xs: round(statistics.median(xs), 3) if xs else None
summ = {"current_spec": cur, "current_spec_subnets": cnt(cur_ran),
        "commit_reveal": cnt([r for r in cur_ran if r["commit_reveal"]]), "yuma3": cnt([r for r in cur_ran if r["yuma3"]]),
        "multi_mechanism": cnt([r for r in cur_ran if (r["mech_count"] or 1) > 1]),
        "liquid_alpha": cnt([r for r in cur_ran if r["liquid_alpha"]]),
        "older_specs": {str(sp): cnt([r for r in ran if r["spec"] == sp]) for sp in sorted({r["spec"] for r in ran if r["spec"] != cur})},
        "pinned": [{"netuid": r["netuid"], "spec": r["spec"], "budget_pin_rao": r["budget_pin_rao"]} for r in ran if r["budget_pin_rao"]],
        "not_exact": [r["netuid"] for r in ran if not r["byte_exact"]],
        "failed": [{"netuid": r["netuid"], "spec": r["spec"], "reason": (r["error"] or r["skipped"] or "")[:200]} for r in R if r["byte_exact"] is None],
        "uids_equal": sum(r["uids_equal"] or 0 for r in ran), "uids_total": sum(r["uids_total"] or 0 for r in ran),
        "replay_epoch_ms_median": med([r["replay_epoch_ms"] for r in ran]), "replay_epoch_ms_max": max((r["replay_epoch_ms"] for r in ran), default=None),
        "replay_wall_ms_median": med([r["replay_wall_ms"] for r in ran]),
        "dump_seconds_median": med([r["dump_seconds"] for r in ran if r["dump_seconds"]])}
out_json.write_text(json.dumps({"format": "yuma-native-validation/2", "batches": batches, "summary": summ, "rows": R}, indent=1, default=str))

f = lambda c: f"{c['exact']}/{c['replayed']}"
yn = lambda b: "Y" if b else ""
pin_s = lambda p: f"{p:+d}" if p else "0"
L = [f"# Native engine validation (finney)\n",
     "Each row: one finney subnet epoch, read from chain storage, replayed by subtensor's own epoch code built at the git tag of the "
     "runtime spec that executed the epoch block, and compared with what the chain stored at that block.\n",
     "## Method\n",
     "- **Dump** (`yumareplay/native.py: dump`): every SubtensorModule item keyed by the subnet (and its mechanism indices), plus the "
     "account-keyed items of its hotkeys and their parents/children, raw, at block E-1; the weight rows and LastUpdate entries that "
     "commit-reveal revealed in `on_initialize` at E (before the epoch) from E; the pending timelocked weight commits "
     "(`TimelockedWeightCommits`) as they stand after that reveal, i.e. read at E without the entries committed by extrinsics in "
     "block E (the epoch masks a validator's weights to UIDs registered after its earliest pending commit); the Pending* emission at "
     "E-2..E+1 for the budgets. "
     "The latest epoch is read from the lite endpoint (entrypoint-finney) when it is under 170 blocks old, otherwise from the archive.",
     "- **Replay** (`native/harness/replay_harness.rs`, see BUILD.md): the pallet's unit-test binary at tag vNNN loads that storage and calls "
     "`epoch_with_mechanism_budgets`, the call `distribute_emission` makes on chain. No subtensor code is changed.",
     "- **Byte-exact** means all of: every output vector the epoch stores (Incentive and ConsensusByMechanism per mechanism, Dividends, "
     "Emission, ValidatorTrust, Consensus, ValidatorPermit, Active, StakeWeight) has identical SCALE bytes; every Bonds row is identical; "
     "and every UID's miner payout in each `IncentiveAlphaEmittedToMiners` event at E equals the replay to the rao.",
     "- **Budget pin**: the miner budget is exact (Pending(E-1) + one block, and it equals the chain's event sum). The validator "
     "(dividend) budget's last per-block increment is floored per pool and not stored anywhere, so it can be off by 1-3 rao. "
     "When only the Emission vector (or, on multi-mechanism subnets, the netuid-level aggregates) differs while payouts and Bonds already "
     "match, the replay is rerun with the dividend budget moved by -3..+3 rao. The pin column says how many rao; 0 = as dumped.\n",
     "## Summary\n",
     f"Runtime spec {cur} (tag v{cur}), one recent epoch per subnet:\n",
     "| Set | Byte-exact / replayed |", "|---|---|",
     f"| All subnets | **{f(summ['current_spec_subnets'])}** |", f"| Commit-reveal | {f(summ['commit_reveal'])} |",
     f"| Yuma3 | {f(summ['yuma3'])} |", f"| Multi-mechanism (2 mechanisms) | {f(summ['multi_mechanism'])} |",
     f"| Liquid alpha | {f(summ['liquid_alpha'])} |"]
for sp, c in summ["older_specs"].items(): L.append(f"| Older spec {sp} (tag v{sp}) | {f(c)} |")
L.append(f"\nMiner payouts: {summ['uids_equal']}/{summ['uids_total']} UID payouts equal to the rao over all replayed epochs. "
         f"Replay time (epoch only, inside the runner): median {summ['replay_epoch_ms_median']} ms, max {summ['replay_epoch_ms_max']} ms; "
         f"whole runner process median {summ['replay_wall_ms_median']} ms. Dump median {summ['dump_seconds_median']} s.\n")
pins = summ["pinned"]
L.append("Budget pins: " + (", ".join(f"SN{p['netuid']} (spec {p['spec']}) {p['budget_pin_rao']:+d} rao" for p in pins) if pins else "none") +
         f" ({len(pins)} of {len(ran)} replays; all others exact with the budgets as dumped).\n")
if summ["failed"]:
    L.append("Not replayed: " + "; ".join(f"SN{x['netuid']}: {x['reason']}" for x in summ["failed"]) + "\n")
L += ["## Per subnet\n",
      "| SN | spec / runner | epoch block | n | CR | Y3 | LA | mech | revealed at E | payouts UIDs equal / total | vectors equal | Bonds | byte-exact | pin (rao) | epoch ms | read from |",
      "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
for r in R:
    if r["byte_exact"] is None:
        L.append(f"| {r['netuid']} | {r['spec'] or ''} / {r['runner_tag'] or ''} | {r['epoch_block'] or ''} | | | | | | | | | | not replayed: {(r['error'] or r['skipped'] or '')[:90]} | | | |"); continue
    L.append(f"| {r['netuid']} | {r['spec']} / {r['runner_tag']} | {r['epoch_block']} | {r['n']} | {yn(r['commit_reveal'])} | {yn(r['yuma3'])} | "
             f"{yn(r['liquid_alpha'])} | {r['mech_count']} | {r['revealed_uids_at_E']} | {r['uids_equal']}/{r['uids_total']} | "
             f"{r['vectors_equal']}/{r['vectors_total']} | {'equal' if r['bonds_equal'] else 'DIFFER'} | {'**yes**' if r['byte_exact'] else 'NO'} | "
             f"{pin_s(r['budget_pin_rao'])} | {r['replay_epoch_ms']} | {r['read_from'] or ''} |")
L.append("\n## Mismatches\n")
bad = [r for r in ran if not r["byte_exact"]]
L.append("None." if not bad else "")
NOTES = {}
for r in bad:
    m = r["mismatch"] or {}
    parts = [f"{k}: {v.get('entries_differ')} entries differ (max off {v.get('max_abs_off')})" for k, v in m.get("vectors", {}).items()]
    parts += [f"{k}: {v['rows_differ']} rows differ (UIDs {v['first_differ_uids']})" for k, v in m.get("bonds", {}).items()]
    parts += [f"payouts mech {k}: {v.get('uids_equal')}/{v.get('uids')} UIDs equal (sum chain {v.get('sum_chain')}, replay {v.get('sum_replay')})" for k, v in m.get("events", {}).items()]
    L.append(f"- SN{r['netuid']} (E {r['epoch_block']}, spec {r['spec']}): " + "; ".join(parts) + ". " + NOTES.get(r["netuid"], ""))
L += ["\n**Resolved: SN13 at E 9,695,614** (was 207 Consensus entries, 7 Bonds rows and 248 payouts off). Cause: the dumper did not "
      "copy the pending commits (`TimelockedWeightCommits`, `WeightCommits`; it treated them as not read by the epoch). On a "
      "commit-reveal subnet `epoch_mechanism_with_budgets` (run_epoch.rs, \"Commit-reveal column mask\") masks each validator's weights to every UID "
      "registered after that validator's earliest unexpired pending commit. At 9,695,614 SN13 had 10 pending commits (blocks "
      "9,695,266-9,695,612 from validators 3, 72, 89, 121, 174, 227; drand rounds not yet published) after the reveal, and UIDs 222, 28 "
      "and 6 had registered at 9,695,342, 9,695,459 and 9,695,556, so the chain masked the weights of validators 3, 89, 121, 174 and 227 "
      "to some or all of those UIDs and the replay did not. Most epochs have no UID registered after a pending commit of a weight-"
      "setting validator, which is why the other subnets (and SN13 at 9,697,054) matched without it. With the commits dumped (state after "
      "the reveal at E) SN13 is byte-exact with the budgets as dumped (re-dumped and replayed on drun, batch val16). The other rows "
      "were dumped before the fix and are byte-exact without it. The earlier reading that SN13's epochs had stopped came from a lagging archive backend: on chain SubnetEpochIndex went "
      "26,867 (9,695,614) to 26,871 (LastEpochBlock 9,697,054).",
      "\n## Limits\n",
      "- One epoch per subnet, mostly the current spec; older specs only where a runner binary exists (v498, v499, v501) and only a few subnets. "
      "Other specs in `spec_tags.json` (last 62 days) have a tag but no built runner here; `native/build.sh` builds one in ~7 min.",
      "- The validator budget's last per-block increment is not stored on chain, so the replay can need a pin of a few rao (above). "
      "A pin never changes miner payouts or Bonds: it is only tried after both already match.",
      "- 44 of the 136 subnets were attempted in the time box (commit-reveal, Yuma3 and multi-mechanism ones first). Three first-pass "
      "dumps (SN4, SN7, SN30) failed on archive reads (backends that lag or have discarded the state, 'Cannot resolve a block range' / "
      "'State already discarded'); each was retried at its next epoch and the retry is the row shown. A subnet whose latest epoch ran "
      "under an older spec (SN16, SN18, SN19: epoch before the v502 upgrade at block 9695242) was replayed with that spec's runner (v501).",
      "- Every row except SN13 was dumped before the pending-commit fix above; they are byte-exact without it.",
      "- Replay reads storage at E-1 and replays the epoch only; the rest of the block (coinbase, swaps, other subnets) is not replayed.\n"]
out_md.write_text("\n".join(L) + "\n")
print(json.dumps(summ, default=str)[:1500])
