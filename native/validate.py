"""Byte-exact validation of the native runner against finney: for each subnet, dump its latest epoch, replay it with
subtensor's own epoch at the runtime tag, and compare every stored output vector, the Bonds rows and every miner
payout (IncentiveAlphaEmittedToMiners) with what the chain stored at the epoch block.
Run it on a build/worker machine (drun), not on the shared box:
  python validate.py RUNNER_BIN RESULTS_JSON [--max N] [--tag v502] [--from-dumps DIR] [NETUID ... | NETUID@EPOCH_BLOCK ...]
Subnets are taken from the chain (all with NetworksAdded), ordered commit-reveal first, then Yuma3, then the rest.
"""
import asyncio, json, os, sys, time, traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from yumareplay import native as N  # noqa: E402


async def subnet_flags(url=N.ARCHIVE):
    from bittensor._transport.interface import SubstrateConnection
    async with SubstrateConnection(url) as c:
        rq = c._session.request
        head = await rq("chain_getFinalizedHead", [])
        codec = await c._runtimes.codec_at(head)
        ent = lambda nm: codec.storage_entry(N.P, nm)
        pre = "0x" + codec.storage_key(ent("NetworksAdded"), []).hex()[:64]
        keys = await rq("state_getKeysPaged", [pre, 1000, pre, head])
        nets = sorted(int.from_bytes(bytes.fromhex(k[-4:]), "little") for k in keys)
        nets = [n for n in nets if n != 0]
        out = {n: {} for n in nets}
        for nm in ("CommitRevealWeightsEnabled", "Yuma3On", "MechanismCountCurrent", "LiquidAlphaOn", "SubnetworkN"):
            ks = {"0x" + codec.storage_key(ent(nm), [n]).hex(): n for n in nets}
            r = await rq("state_queryStorageAt", [list(ks), head])
            got = {k: v for g in r for k, v in g["changes"]}
            for k, n in ks.items():
                v = got.get(k)
                out[n][nm] = int.from_bytes(bytes.fromhex(v[2:]), "little") if v else None
        return int((await rq("chain_getHeader", [head]))["number"], 16), out


def main():
    a = sys.argv[1:]
    runner, res_path = a[0], Path(a[1])
    mx = int(a[a.index("--max") + 1]) if "--max" in a else 10 ** 6
    tag = a[a.index("--tag") + 1] if "--tag" in a else "v502"
    only = [int(x) for i, x in enumerate(a) if i >= 2 and x.isdigit() and a[i - 1] not in ("--max",)]
    # NETUID@BLOCK: replay that epoch block instead of the subnet's latest epoch (re-validating a recorded row)
    at = {int(x.split("@")[0]): int(x.split("@")[1]) for x in a[2:] if "@" in x and x.replace("@", "").isdigit()}
    only += [n for n in at if n not in only]
    dumps = res_path.parent / "dumps"; dumps.mkdir(parents=True, exist_ok=True)
    from_dumps = {}
    if "--from-dumps" in a:  # replay saved dumps again (no chain reads)
        src = Path(a[a.index("--from-dumps") + 1])
        from_dumps = {int(p.name[2:].split("_")[0]): p for p in sorted(src.glob("sn*_*.json.gz"))}
        prev = json.loads((src.parent / res_path.name).read_text()) if (src.parent / res_path.name).exists() else {}
        head, flags = prev.get("head_at_start"), {int(k): v for k, v in prev.get("subnet_flags_at_head", {}).items()}
        flags = flags or {n: {} for n in from_dumps}
        flags = {n: f for n, f in flags.items() if n in from_dumps}
    else:
        for attempt in range(6):  # DNS / connect hiccups on fresh worker machines
            try:
                head, flags = asyncio.run(subnet_flags()); break
            except Exception as ex:
                print(f"subnet_flags failed ({ex}), retry", flush=True); time.sleep(20 * (attempt + 1))
        else:
            raise SystemExit("cannot reach the archive")
    order = sorted(flags, key=lambda n: (not flags[n].get("CommitRevealWeightsEnabled"), not flags[n].get("Yuma3On"),
                                         (flags[n].get("MechanismCountCurrent") or 1) <= 1, n))
    if only: order = [n for n in order if n in only]
    results = {"runner": runner, "tag": tag, "head_at_start": head, "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "subnet_flags_at_head": flags, "subnets": []}
    for netuid in order[:mx]:
        rec = {"netuid": netuid}
        try:
            if from_dumps:
                d = N.load(from_dumps[netuid]); rec["dump_seconds"] = d["dump_seconds"]
            else:
                t0 = time.time()
                d = N.dump(netuid, at.get(netuid))
                rec["dump_seconds"] = round(time.time() - t0, 2)
                N.save(d, dumps / f"sn{netuid}_{d['epoch_block']}.json.gz")
            rec.update(epoch_block=d["epoch_block"], spec=d["spec_E-1"], flags=d["flags"], kv=len(d["kv"]), rpc_calls=d["rpc_calls"],
                       revealed_uids_at_E=len(d["revealed_uids_at_E"]), budgets=d["budgets"],
                       chain_event_mechs=sorted(d["chain_miner_events"]))
            if d["spec_E-1"] != int(tag.lstrip("v")):
                rec["skipped"] = f"epoch ran under spec {d['spec_E-1']}, runner is {tag}"
            else:
                wd = res_path.parent / "runs" / f"sn{netuid}"
                o = N.run_pinned(d, tag, binary=runner, workdir=wd)
                rec.update(replay_epoch_ms=o["epoch_ms"], replay_wall_ms=o["wall_ms"])
                cmp = N.compare(d, o)
                rec["compare"] = cmp; rec["byte_exact"] = cmp["byte_exact"]
                rec["byte_exact_unadjusted_budgets"] = o["first_compare"]["byte_exact"]
                rec["budget_delta_rao"] = o["budget_delta_rao"]
                if not o["first_compare"]["byte_exact"]:
                    rec["compare_unadjusted_budgets"] = o["first_compare"]
        except Exception as ex:
            rec["error"] = f"{type(ex).__name__}: {ex}"[:500]; rec["traceback"] = traceback.format_exc()[-1500:]
        results["subnets"].append(rec)
        ok = sum(1 for r in results["subnets"] if r.get("byte_exact"))
        print(f"sn{netuid}: {rec.get('byte_exact', rec.get('skipped') or rec.get('error'))} dump {rec.get('dump_seconds')}s "
              f"replay {rec.get('replay_epoch_ms')}ms  [{ok}/{len(results['subnets'])}]", flush=True)
        results["finished"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        res_path.write_text(json.dumps(results, indent=1, default=str))
        time.sleep(0 if from_dumps else 1)


if __name__ == "__main__":
    main()
