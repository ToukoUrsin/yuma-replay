"""Write RESULT.md from cases.jsonl, summary.json, selected.json, candidates.json and fetch_*.jsonl. Every number in
RESULT.md comes from these files; the 'What we may claim' paragraph is passed in as --claim."""
import argparse, glob, json

ap = argparse.ArgumentParser()
ap.add_argument("--work", default=".")
ap.add_argument("--out", default="RESULT.md")
ap.add_argument("--claim", default="")
a = ap.parse_args()
W = a.work
S = json.load(open(f"{W}/summary.json"))
rows = [json.loads(l) for l in open(f"{W}/cases.jsonl")]
sel = json.load(open(f"{W}/selected.json"))
cand = json.load(open(f"{W}/candidates.json"))
fetch = [json.loads(l) for f in sorted(glob.glob(f"{W}/fetch_*.jsonl")) for l in open(f)]
inc = [r for r in rows if not r.get("excluded")]
R, C = S["raw"], S["clipped01"]
pct = lambda x: f"{100 * x:.1f}%"
ci = lambda c: f"[{100 * c[0]:.1f}, {100 * c[1]:.1f}] pp"
cim = lambda c: f"[{100 * c[0]:.1f}%, {100 * c[1]:.1f}%]"
L = []
L.append("# Baseline test (E3): exact-replay attribution vs the Taostats-style heuristic\n")
L.append(f"n = **{S['n']}** real finney pay drops ({S['subnets']} subnets, {S['commit_reveal_cases']} on commit-reveal subnets, "
         f"epoch blocks {S['E2_range'][0]}-{S['E2_range'][1]}, about the last 10 days). {S['n_drops_selected']} drops were picked by script; "
         f"{S['n_excluded']} excluded ({', '.join(f'{v}: {k}' for k, v in S['excluded_reasons'].items()) or 'none'}).\n")
L.append("## Result\n")
L.append("Share of the UID's drop restored when only the named input is set back to its E1 value, measured by the exact replay (1.0 = the old pay comes back to the u16):\n")
L.append("| Method | Mean restored | Median | 95% CI of mean | Cases >= 90% |")
L.append("|---|---|---|---|---|")
L.append(f"| Ours: single input with the largest restored share in the exact replay | **{pct(R['mean_ours'])}** | {pct(R['median_ours'])} | {cim(R['ci95_mean_ours'])} | {R['cases_ge90_ours']}/{S['n']} |")
L.append(f"| Baseline 1: largest stake x drop in normalised weight on the UID | **{pct(R['mean_baseline1'])}** | {pct(R['median_baseline1'])} | {cim(R['ci95_mean_b1'])} | {R['cases_ge90_b1']}/{S['n']} |")
L.append(f"| Baseline 2: largest-stake validator whose weight on the UID fell | **{pct(R['mean_baseline2'])}** | {pct(R['median_baseline2'])} | {cim(R['ci95_mean_b2'])} | {R['cases_ge90_b2']}/{S['n']} |")
L.append("")
L.append(f"Paired difference, ours minus baseline (bootstrap over cases, 10,000 resamples, seed 20261211, percentile CI):\n")
L.append(f"- vs baseline 1: **{100 * R['diff_ours_minus_b1']:+.1f} pp**, 95% CI {ci(R['ci95_ours_minus_b1'])}; ours higher in {R['cases_ours_better_b1']} cases, equal in {R['cases_equal_b1']}.")
L.append(f"- vs baseline 2: **{100 * R['diff_ours_minus_b2']:+.1f} pp**, 95% CI {ci(R['ci95_ours_minus_b2'])}; ours higher in {R['cases_ours_better_b2']} cases, equal in {R['cases_equal_b2']}.")
L.append(f"- Shares clipped to [0, 1] (no credit for overshoot): ours {pct(C['mean_ours'])}, baseline 1 {pct(C['mean_baseline1'])}, baseline 2 {pct(C['mean_baseline2'])}; "
         f"differences {100 * C['diff_ours_minus_b1']:+.1f} pp {ci(C['ci95_ours_minus_b1'])} and {100 * C['diff_ours_minus_b2']:+.1f} pp {ci(C['ci95_ours_minus_b2'])}.\n")
L.append(f"Baseline 1 names a different validator than ours in **{S['baseline1_names_different_validator']}/{S['n']}** cases "
         f"(a different input in {S['baseline1_names_different_input']}; names nobody because no validator's weight on the UID fell in {S['baseline1_names_nobody']}). "
         f"Baseline 2: different validator in **{S['baseline2_names_different_validator']}/{S['n']}** (different input {S['baseline2_names_different_input']}, nobody {S['baseline2_names_nobody']}).\n")
L.append(f"A single input restores >= 90% in **{S['single_cause_ge_90']}/{S['n']}** cases. Greedy minimal set size (best-first over all single inputs, stop at 90%): "
         + ", ".join(f"{k}: {v}" for k, v in sorted(S['minimal_set_size_hist'].items(), key=lambda t: (t[0] == 'None', t[0].zfill(3)))) + " (None = 90% not reached by single-input reverts).\n")
L.append("Cause class (group reverts; a single input >= 90% decides it first): " + ", ".join(f"{k}: {v}" for k, v in sorted(S['cause_class'].items(), key=lambda t: -t[1]))
         + f". No active validator weights the UID at E2 in {S['no_validator_weights_uid_E2']}/{S['n']} cases. Our top input kind: "
         + ", ".join(f"{k}: {v}" for k, v in S['ours_kind'].items()) + ". Size of drop: " + ", ".join(f"{k}: {v}" for k, v in S['rel_drop_hist'].items()) + ".\n")
RO, MC = S["row_only_variant"], S.get("multi_cause_sets")
L.append(f"Sensitivity, rows reverted without their last_update (the validator keeps its E2 activity): ours {pct(RO['mean_ours'])}, baseline 1 {pct(RO['mean_baseline1'])}, baseline 2 {pct(RO['mean_baseline2'])}; "
         f"differences {100 * RO['diff_ours_minus_b1']:+.1f} pp {ci(RO['ci95_ours_minus_b1'])} and {100 * RO['diff_ours_minus_b2']:+.1f} pp {ci(RO['ci95_ours_minus_b2'])}.\n")
NS = S["not_single_cause"]
L.append(f"Drops with no single cause (best single input < 90%): {NS['n']}/{S['n']}. There the best single input restores {pct(NS['mean_ours_single'])} on average (baseline 1 the same {pct(NS['mean_baseline1'])}); "
         f"the greedy set reaches >= 90% in {NS['reached_90_with_set']} of them (mean {pct(NS['mean_minimal_set_restored'])}).")
if MC:
    L.append(f"Extra check on those {MC['n']} multi-input drops: reverting baseline 1's top-k validators (k = our set size, mean {MC['set_size_mean']}) restores {pct(MC['mean_baseline1_topk_same_size'])} vs {pct(MC['mean_ours_greedy_set'])} for the greedy set; "
             f"difference {100 * MC['diff']:+.1f} pp, 95% CI {ci(MC['ci95_diff'])} (ours better {MC['cases_ours_better']}, equal {MC['cases_equal']}, baseline better {MC['cases_baseline_better']}).\n")
dv = S["different_validator_cases"]
if dv:
    L.append("Every case where the baselines name a different validator is a tie at 0% (no single input restores anything): " + "; ".join(f"SN{d['netuid']} UID {d['uid']} (ours {d['ours']} {pct(d['ours_restored'])}, B1 weights[{d['b1']}] {pct(d['b1_restored'])})" for d in dv) + ".\n")
if a.claim:
    L.append("## What we may claim\n")
    L.append(a.claim + "\n")
L.append("## Per case\n")
L.append("| SN | UID | CR | E2 | u16 E1 -> E2 | exact (UIDs off E1/E2) | ours | restored | B1 | restored | B2 | restored | min set | class |")
L.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
for r in rows:
    if r.get("excluded"):
        L.append(f"| {r['netuid']} | {r['uid']} | {'yes' if r.get('commit_reveal') else 'no'} | {r['E2']} | {r.get('chain_uid_E1', '')} -> {r.get('chain_uid_E2', '')} | "
                 f"{r.get('uids_differ_E1')}/{r.get('uids_differ_E2')} | excluded: {r.get('excluded_reason')} | | | | | | | |")
        continue
    b1, b2 = r.get("baseline1") or {}, r.get("baseline2") or {}
    L.append(f"| {r['netuid']} | {r['uid']} | {'yes' if r['commit_reveal'] else 'no'} | {r['E2']} | {r['chain_uid_E1']} -> {r['chain_uid_E2']} | 0/0 | "
             f"{r['ours']['input'] if r.get('ours') else '-'} | {pct(r['ours_restored'])} | {('weights[%d]' % b1['validator']) if b1 else 'nobody'} | {pct(r['baseline1_restored'])} | "
             f"{('weights[%d]' % b2['validator']) if b2 else 'nobody'} | {pct(r['baseline2_restored'])} | {r['minimal_set_size'] if r['minimal_set_size'] else '>' + str(len(r['greedy_steps'])) + ' (' + pct(r['minimal_set_restored']) + ')'} | {r['cause_class']} |")
L.append("")
ft = [f for f in fetch if f.get("ok")]
L.append("## How it ran\n")
L.append(f"- Selection (scan.py on drun, Fly): {len(cand['points'])} sample points every {cand['step']} blocks from {cand['start']} to head {cand['head']}; at each point, batched storage reads of Incentive and LastMechansimStepBlock for all 128 subnets at X and X + tempo. "
         f"{cand['pairs_consecutive']} consecutive-epoch subnet pairs checked; {len(cand['candidates'])} drops found, {sel['eligible']} eligible after the rules (same hotkey, inc_E1 >= 1000/65535, not the owner UID, 1 mechanism, Yuma) on {sel['eligible_subnets']} subnets. "
         f"Archive: {cand['stats']['requests']} requests, {cand['stats']['policy_refusals']} 'Historical work rate limit exceeded' refusals (waited out), {round(cand['t_s'] / 60, 1)} min.")
L.append(f"- select_cases.py: seeded shuffle ({sel['rule']['seed']}), at most {sel['rule']['per_subnet']} cases per subnet and one per (subnet, epoch), first {sel['rule']['n']} taken.")
L.append(f"- fetch.py on 2 drun machines (one shard each, sequential per machine): both epochs' inputs per case with s1's lean_epoch_inputs (metagraph + hyperparameters runtime calls at E-1, weights at E, stored Incentive at E), saved to inputs/<netuid>_<E>.json.gz so every number here re-runs offline. "
         f"{len(ft)} cases fetched, {sum(f['requests'] for f in fetch)} requests, {sum(f['policy_refusals'] for f in fetch)} refusals, {sum(f['timeouts'] for f in fetch)} timeouts, median {sorted(f['t_s'] for f in ft)[len(ft) // 2] if ft else 0:.0f} s per case. "
         "(SN17's two epochs were reused from s1's cache.)")
L.append("- analyze.py (offline, yumareplay engine as in s1) -> cases.jsonl; summarize.py -> summary.json; this file by make_result.py.")
L.append("")
L.append("## Definitions and limits\n")
L.append("- Restored share = (u16 after the revert - u16 at E2) / (u16 at E1 - u16 at E2) for the UID, in the exact replay of E2. It can exceed 100% (overshoot) or be negative; the raw mean is the headline, the clipped mean is shown beside it.")
L.append("- Single inputs: one validator's weight row together with its last_update, or one validator's stake together with its permit, for UIDs with the same hotkey at E1 and E2 and active permitted stake in either epoch.")
L.append("- Ours is the argmax of the same referee over a candidate set that contains every row a baseline can name, so ours >= each baseline in every case by construction. The test measures how much a weight-history reading loses against the replay, not whether the replay can be beaten.")
L.append("- Baselines read the stored rows normalised to sum 1 and the validator's total stake at E2, as a weight-history page shows them; they do not see masking (activity cutoff, outdated weights) or consensus clipping. When no validator's weight on the UID fell, a baseline names nobody and scores 0.")
L.append("- 'Via set_weights / CR reveal' is from the subnet's commit_reveal hyperparameter at E2 (on a CR subnet rows change only by reveals); the extrinsics were not read in this test (s1's followup.py does that per case).")
L.append("- Reverting a row together with its old last_update can make that validator inactive at the E2 block (activity cutoff), so on a few subnets (SN19 tempo 7200, SN28) reverting all rows gives a negative share and no single input explains the drop; the row-only sensitivity line above covers this.")
L.append("- Incentive only (miner pay). Dividends, multi-mechanism subnets and non-Yuma consensus were not tested. The greedy minimal set is not proven minimal.")
open(a.out, "w").write("\n".join(L) + "\n")
print(a.out)
