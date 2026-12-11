"""native-validation.json -> VALIDATION.md table. usage: python summarize.py native-validation.json VALIDATION.md"""
import json, statistics, sys

r = json.load(open(sys.argv[1]))
subs = r["subnets"]
ran = [s for s in subs if "compare" in s]
ok = [s for s in ran if s["byte_exact"]]
cr = [s for s in ran if s["flags"]["commit_reveal"]]
y3 = [s for s in ran if s["flags"]["yuma3"]]
mm = [s for s in ran if s["flags"]["mech_count"] > 1]
la = [s for s in ran if s["flags"]["liquid_alpha"]]
cnt = lambda xs: f"{sum(1 for s in xs if s['byte_exact'])}/{len(xs)}"
med = lambda xs: statistics.median(xs) if xs else None
L = []
L.append(f"# Native engine validation ({r['tag']}, finney)\n")
L.append(f"Generated from `native-validation.json` (batch started {r['started']}, archive head {r['head_at_start']}). "
         f"Runner: subtensor `{r['tag']}` pallet test binary with `harness/replay_harness.rs`. Each subnet: latest epoch on the archive, "
         "replayed once, compared with what the chain stored at the epoch block.\n")
L.append("Byte-exact means all of: every output vector the epoch stores (Incentive and ConsensusByMechanism per mechanism, "
         "Dividends, Emission, ValidatorTrust, Consensus, ValidatorPermit, Active, StakeWeight) has identical SCALE bytes; every "
         "Bonds row is identical; every UID's miner payout in each `IncentiveAlphaEmittedToMiners` event is equal to the rao.\n")
L.append("## Summary\n")
L.append("| Set | Byte-exact / replayed |\n|---|---|")
L.append(f"| All subnets | **{len(ok)}/{len(ran)}** |")
L.append(f"| Commit-reveal | {cnt(cr)} |\n| Yuma3 | {cnt(y3)} |\n| Liquid alpha | {cnt(la)} |\n| Multi-mechanism (2+) | {cnt(mm)} |")
skipped = [s for s in subs if "skipped" in s]; errs = [s for s in subs if "error" in s]
L.append(f"\nNot replayed: {len(skipped)} skipped (epoch under another spec), {len(errs)} errors.\n")
ds = [s["dump_seconds"] for s in ran]; es = [s["replay_epoch_ms"] for s in ran]; ws = [s["replay_wall_ms"] for s in ran]
L.append("## Timing\n")
L.append(f"- Dump (archive reads, one subnet epoch): median {med(ds):.1f} s, max {max(ds):.1f} s, total {sum(ds):.0f} s; "
         f"RPC calls median {med([s['rpc_calls'] for s in ran]):.0f}.")
L.append(f"- Replay, epoch only (inside the runner): median {med(es):.1f} ms, max {max(es):.1f} ms.")
L.append(f"- Replay, whole runner process (load {med([s['kv'] for s in ran]):.0f} kv median, run, write): median {med(ws):.0f} ms, max {max(ws):.0f} ms.\n")
L.append("## Per subnet\n")
L.append("| SN | epoch block | n | CR | Y3 | LA | mech | revealed at E | vectors equal | Bonds | miner payouts (UIDs equal) | byte-exact | dump s | epoch ms |")
L.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
for s in subs:
    if "compare" not in s:
        L.append(f"| {s['netuid']} | {s.get('epoch_block','')} | | | | | | | | | | {s.get('skipped') or s.get('error','')[:80]} | | |"); continue
    c, f = s["compare"], s["flags"]
    pay = "; ".join(f"{e.get('uids_equal')}/{e.get('uids')}" if e.get("present") else "missing" for e in c["events"].values())
    L.append(f"| {s['netuid']} | {s['epoch_block']} | {f['n']} | {'Y' if f['commit_reveal'] else ''} | {'Y' if f['yuma3'] else ''} | "
             f"{'Y' if f['liquid_alpha'] else ''} | {f['mech_count']} | {s['revealed_uids_at_E']} | {c['vectors_equal']}/{c['vectors_total']} | "
             f"{'equal' if c['bonds_equal'] else 'DIFFER'} | {pay} | {'**yes**' if s['byte_exact'] else 'NO'} | {s['dump_seconds']} | {s['replay_epoch_ms']} |")
L.append("\n## Mismatches\n")
bad = [s for s in ran if not s["byte_exact"]]
if not bad: L.append("None.")
for s in bad:
    c = s["compare"]
    parts = [f"{k}: {v.get('entries_differ')} entries differ (max off {v.get('max_abs_off')}, UIDs {v.get('first_uids')})" for k, v in c["vectors"].items() if not v["bytes_equal"]]
    parts += [f"{k}: {v['rows_differ']} rows differ (UIDs {v['first_differ_uids']})" for k, v in c["maps"].items() if v["rows_differ"]]
    parts += [f"event {k}: {v}" for k, v in c["events"].items() if not (v.get("present") and v["uids_equal"] == v["uids"])]
    L.append(f"- SN{s['netuid']} (E {s['epoch_block']}): " + "; ".join(parts) + f". Cause: {s.get('cause', 'see below')}")
open(sys.argv[2], "w").write("\n".join(L) + "\n")
print(f"{len(ok)}/{len(ran)} byte-exact; CR {cnt(cr)}; Y3 {cnt(y3)}; MM {cnt(mm)}; LA {cnt(la)}")
