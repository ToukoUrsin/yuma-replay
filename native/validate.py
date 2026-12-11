"""Byte-exact validation of the native runner against finney: for each subnet, dump its latest epoch, replay it with
subtensor's own epoch at the runtime tag, and compare every stored output vector, the Bonds rows and every miner
payout (IncentiveAlphaEmittedToMiners) with what the chain stored at the epoch block.
Run it on a build/worker machine (drun), not on the shared box:
  python validate.py RUNNER_BIN RESULTS_JSON [--max N] [--tag v502] [--from-dumps DIR] [NETUID ... | NETUID@EPOCH_BLOCK ...]
Subnets are taken from the chain (all with NetworksAdded), ordered commit-reveal first, then Yuma3, then the rest.

Every subnet, its latest epoch (the full table in VALIDATION.md):
  python validate.py --all --at latest BIN_DIR RESULTS_JSON [--shard I/K] [--deadline MIN]
reads every netuid at the finalized head, excludes root and subnets with no Yuma epoch in the last 2 days (reason listed
in "excluded"), and dumps each remaining subnet's latest epoch from the finney lite endpoint while that epoch is inside
the endpoint's state window (an epoch that is not waits for the subnet's next epoch; one whose next epoch is far off, or
everything left at the deadline, is read from the archive). BIN_DIR holds <tag>/replay-runner (or pass one runner file).
--shard I/K takes every K-th netuid from I (parallel machines). Merge with --rereplay, then summarize.py.
Rows that failed (e.g. the archive lagging behind the lite endpoint) are dumped again, at the same epoch block, with
  python validate.py --retry-failed BIN_DIR results/all.json results/retry/all.json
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


TWO_DAYS = 14400  # blocks
LITE_MIN_AGE, LITE_MAX_AGE = 3, 160  # an epoch E is read from the lite endpoint when head - E is in this range


async def sweep_state(url=N.LITE):
    """Every netuid at the finalized head with what decides inclusion, plus the raw keys of LastMechansimStepBlock (for
    cheap refreshes on a plain websocket)."""
    from bittensor._transport.interface import SubstrateConnection
    async with SubstrateConnection(url) as c:
        rq = c._session.request
        head = await rq("chain_getFinalizedHead", [])
        codec = await c._runtimes.codec_at(head)
        ent = lambda nm: codec.storage_entry(N.P, nm)
        pre = "0x" + codec.storage_key(ent("NetworksAdded"), []).hex()[:64]
        keys = await rq("state_getKeysPaged", [pre, 1000, pre, head])
        nets = sorted(int.from_bytes(bytes.fromhex(k[-4:]), "little") for k in keys)
        out = {n: {} for n in nets}
        names = ("CommitRevealWeightsEnabled", "Yuma3On", "MechanismCountCurrent", "LiquidAlphaOn", "SubnetworkN", "Tempo",
                 "LastMechansimStepBlock", "LastYumaStepBlock", "SubnetEpochConsensus", "LastEpochBlock")
        lkeys = {}
        for nm in names:
            ks = {"0x" + codec.storage_key(ent(nm), [n]).hex(): n for n in nets}
            if nm == "LastMechansimStepBlock": lkeys = {n: k for k, n in ks.items()}
            r = await rq("state_queryStorageAt", [list(ks), head])
            got = {k: v for g in r for k, v in g["changes"]}
            for k, n in ks.items():
                v = got.get(k)
                out[n][nm] = int.from_bytes(bytes.fromhex(v[2:]), "little") if v else None
        return int((await rq("chain_getHeader", [head]))["number"], 16), out, lkeys


def exclusion(n, f, head):
    if n == 0: return "root network (netuid 0): no Yuma epoch, root weights only"
    if f.get("SubnetEpochConsensus") == 1: return "Null epoch consensus (largest-stake validator's weights), not Yuma"
    if not f.get("Tempo"): return "tempo 0: epochs disabled"
    ly = f.get("LastYumaStepBlock")
    if ly is None or head - ly > TWO_DAYS:
        return f"no Yuma epoch in the last 2 days (last Yuma step {ly}, last epoch slot {f.get('LastEpochBlock')}, tempo {f.get('Tempo')})"
    if f.get("LastMechansimStepBlock") != ly:
        return f"latest epoch {f.get('LastMechansimStepBlock')} was not a Yuma epoch (last Yuma step {ly})"
    return None


def lite_heads(lkeys):
    """(head, {netuid: LastMechansimStepBlock}) from the lite endpoint on one plain websocket."""
    from websockets.sync.client import connect
    with connect(N.LITE, max_size=2 ** 24, open_timeout=30) as ws:
        def q(m, p):
            ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": m, "params": p}))
            r = json.loads(ws.recv(timeout=60))
            if "error" in r: raise RuntimeError(str(r["error"]))
            return r["result"]
        h = q("chain_getFinalizedHead", [])
        head = int(q("chain_getHeader", [h])["number"], 16)
        r = q("state_queryStorageAt", [list(lkeys.values()), h])
        got = {k: v for g in r for k, v in g["changes"]}
        return head, {n: int.from_bytes(bytes.fromhex(got[k][2:]), "little") for n, k in lkeys.items() if got.get(k)}


def runner_for(bins, tag):
    p = Path(bins)
    return p if p.is_file() else p / tag / "replay-runner"


def replay_into(rec, d, bins, wd):
    tag = N.tag_for_spec(d["spec_E-1"])
    rec.update(epoch_block=d["epoch_block"], spec=d["spec_E-1"], tag=tag, flags=d["flags"], kv=len(d["kv"]),
               rpc_calls=d["rpc_calls"], revealed_uids_at_E=len(d["revealed_uids_at_E"]), budgets=d["budgets"],
               chain_event_mechs=sorted(d["chain_miner_events"]), read_from="lite" if d.get("url") == N.LITE else "archive")
    exe = runner_for(bins, tag)
    if not exe.exists():
        rec["skipped"] = f"epoch ran under spec {d['spec_E-1']}, no runner {tag} here"; return
    o = N.run_pinned(d, tag, binary=exe, workdir=wd)
    rec.update(replay_epoch_ms=o["epoch_ms"], replay_wall_ms=o["wall_ms"])
    cmp = N.compare(d, o)
    rec["compare"] = cmp; rec["byte_exact"] = cmp["byte_exact"]
    rec["byte_exact_unadjusted_budgets"] = o["first_compare"]["byte_exact"]
    rec["budget_delta_rao"] = o["budget_delta_rao"]
    if not o["first_compare"]["byte_exact"]:
        rec["compare_unadjusted_budgets"] = o["first_compare"]
    try:  # budgets computed from the coinbase inputs (no pin): see native.budgets_exact
        bx = N.budgets_exact(d)
        rec["budgets_exact"] = bx
        if bx.get("local") is not None:
            ov = [f"budgets {bx['miner']} {bx['local']} {bx['root']}"]
            ox = N.run(d, tag, ov, binary=exe, workdir=Path(wd) / "exact")
            cx = N.compare(d, ox)
            rec["byte_exact_exact_budgets"] = cx["byte_exact"]
            if not cx["byte_exact"]: rec["compare_exact_budgets"] = cx
    except Exception as ex:  # noqa: BLE001
        rec["budgets_exact_error"] = f"{type(ex).__name__}: {ex}"[:300]


def sweep(a):
    """--all --at latest: every subnet with a recent Yuma epoch, its latest epoch, lite endpoint first."""
    bins, res_path = a[0], Path(a[1])
    shard = a[a.index("--shard") + 1] if "--shard" in a else "0/1"
    si, sk = (int(x) for x in shard.split("/"))
    deadline = time.time() + 60 * float(a[a.index("--deadline") + 1] if "--deadline" in a else 45)
    dumps = res_path.parent / "dumps"; dumps.mkdir(parents=True, exist_ok=True)
    for attempt in range(6):
        try:
            head, flags, lkeys = asyncio.run(sweep_state()); break
        except Exception as ex:
            print(f"sweep_state failed ({ex}), retry", flush=True); time.sleep(15 * (attempt + 1))
    else:
        raise SystemExit("cannot read the subnet list")
    excluded = {n: why for n, f in flags.items() if (why := exclusion(n, f, head))}
    todo = [n for n in sorted(flags) if n not in excluded]
    mine = [n for i, n in enumerate(todo) if i % sk == si]
    results = {"mode": "all-latest", "shard": shard, "runner": str(bins), "head_at_start": head,
               "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "subnet_flags_at_head": flags,
               "excluded": {str(n): w for n, w in excluded.items()}, "included_total": len(todo),
               "this_shard": mine, "subnets": []}
    remaining, fails = set(mine), {}
    print(f"head {head}: {len(flags)} netuids, {len(excluded)} excluded, {len(todo)} to validate, shard {shard}: {len(mine)}", flush=True)

    def do(n, E, url):
        rec = {"netuid": n}
        t0 = time.time()
        try:
            os.environ["YUMA_DUMP_LITE"] = "0"
            d = N.dump(n, E, url)
            rec["dump_seconds"] = round(time.time() - t0, 2)
            N.save(d, dumps / f"sn{n}_{d['epoch_block']}.json.gz")
            replay_into(rec, d, bins, res_path.parent / "runs" / f"sn{n}")
        except Exception as ex:
            rec["error"] = f"{type(ex).__name__}: {ex}"[:500]; rec["traceback"] = traceback.format_exc()[-1500:]
        return rec

    def record(rec):
        results["subnets"].append(rec)
        results["finished"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        res_path.write_text(json.dumps(results, indent=1, default=str))
        ok = sum(1 for r in results["subnets"] if r.get("byte_exact"))
        print(f"sn{rec['netuid']}: {rec.get('byte_exact', rec.get('skipped') or rec.get('error'))} E {rec.get('epoch_block')} "
              f"{rec.get('read_from')} dump {rec.get('dump_seconds')}s pin {rec.get('budget_delta_rao')} exact-budget "
              f"{rec.get('byte_exact_exact_budgets')}  [{ok}/{len(results['subnets'])}, {len(remaining)} left]", flush=True)

    while remaining:
        try:
            h, last = lite_heads({n: lkeys[n] for n in remaining})
        except Exception as ex:
            print(f"lite head read failed ({str(ex)[:100]})", flush=True); time.sleep(20); continue
        age = {n: h - last[n] for n in remaining if n in last}
        inwin = sorted((n for n in age if LITE_MIN_AGE <= age[n] <= LITE_MAX_AGE), key=lambda n: -age[n])
        if inwin and fails.get(inwin[0], 0) < 3:
            n = inwin[0]
            rec = do(n, last[n], N.LITE)
            if "error" in rec and fails.get(n, 0) < 2:
                fails[n] = fails.get(n, 0) + 1; print(f"sn{n}: lite dump failed ({rec['error'][:100]}), retry later", flush=True)
                time.sleep(5); continue
            remaining.discard(n); record(rec); time.sleep(1); continue
        # nothing in the lite window: use the wait on an archive read of the subnet whose next epoch is furthest off
        tempo = lambda n: flags[n].get("Tempo") or 360
        eta = {n: tempo(n) - age[n] + LITE_MIN_AGE for n in age}
        far = sorted((n for n in remaining if n not in age or eta.get(n, 10 ** 6) > 45 or time.time() > deadline),
                     key=lambda n: -eta.get(n, 10 ** 6))
        if far:
            n = far[0]
            rec = do(n, last.get(n), N.ARCHIVE)
            if "error" in rec and fails.get(n, 0) < 2 and time.time() < deadline:
                fails[n] = fails.get(n, 0) + 1; print(f"sn{n}: archive dump failed ({rec['error'][:100]}), retry", flush=True)
                time.sleep(10); continue
            remaining.discard(n); record(rec); time.sleep(2); continue
        time.sleep(12)
    print("done", flush=True)


def rereplay(a):
    """--rereplay BIN OUT.json SWEEP_RESULT.json...: replay the dumps of finished sweep shards again (no chain reads),
    e.g. after a change to the budget derivation, and merge the shards into one result file."""
    bins, out = a[0], Path(a[1])
    merged = {"mode": "all-latest", "runner": str(bins), "subnets": [], "excluded": {}, "shards": []}
    for p in map(Path, a[2:]):
        r = json.loads(p.read_text())
        merged["shards"].append({k: r.get(k) for k in ("shard", "head_at_start", "started", "finished", "included_total")} | {"file": str(p)})
        merged["excluded"].update(r.get("excluded", {})); merged["included_total"] = r.get("included_total")
        merged.setdefault("subnet_flags_at_head", {}).update(r.get("subnet_flags_at_head", {}))
        merged["head_at_start"] = min(x for x in (merged.get("head_at_start"), r.get("head_at_start")) if x)
        for s in r["subnets"]:
            dp = p.parent / "dumps" / f"sn{s['netuid']}_{s.get('epoch_block')}.json.gz"
            if s.get("epoch_block") and dp.exists():
                rec = {k: s[k] for k in ("netuid", "dump_seconds") if k in s}
                try:
                    replay_into(rec, N.load(dp), bins, out.parent / "rereplay" / f"sn{s['netuid']}")
                except Exception as ex:
                    rec["error"] = f"{type(ex).__name__}: {ex}"[:500]
                rec["dump_file"] = str(dp)
            else:
                rec = s
            merged["subnets"].append(rec)
            print(f"sn{rec['netuid']}: pinned {rec.get('byte_exact')} unpinned {rec.get('byte_exact_unadjusted_budgets')} "
                  f"exact-budget {rec.get('byte_exact_exact_budgets')} {rec.get('error', '')}", flush=True)
    merged["subnets"].sort(key=lambda s: s["netuid"])
    out.write_text(json.dumps(merged, indent=1, default=str))


def retry_failed(a):
    """--retry-failed BIN_DIR MERGED.json OUT.json: dump again (from the archive) every row of a merged sweep that has an
    error, at the epoch block the sweep picked (parsed from the error, else the subnet's latest epoch), replay it, and
    write MERGED with those rows replaced to OUT.json (e.g. the archive lagged behind the lite endpoint during the sweep)."""
    import re
    bins, src, out = a[0], Path(a[1]), Path(a[2])
    merged = json.loads(src.read_text())
    dumps = out.parent / "dumps"; dumps.mkdir(parents=True, exist_ok=True)
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    for i, s in enumerate(merged["subnets"]):
        if "error" not in s: continue
        n = s["netuid"]
        m = re.search(r"block (\d+) not produced yet", s["error"])
        E = int(m.group(1)) - 1 if m else s.get("epoch_block")
        rec = {"netuid": n, "retry_of": s["error"][:200]}
        for attempt in range(3):
            t0 = time.time()
            try:
                d = N.dump(n, E, N.ARCHIVE)
                rec["dump_seconds"] = round(time.time() - t0, 2)
                N.save(d, dumps / f"sn{n}_{d['epoch_block']}.json.gz")
                replay_into(rec, d, bins, out.parent / "runs" / f"sn{n}")
                rec["dump_file"] = str(dumps / f"sn{n}_{d['epoch_block']}.json.gz")
                rec.pop("error", None); break
            except Exception as ex:  # noqa: BLE001
                rec["error"] = f"{type(ex).__name__}: {ex}"[:500]; rec["traceback"] = traceback.format_exc()[-1500:]
                time.sleep(20 * (attempt + 1))
        merged["subnets"][i] = rec
        print(f"sn{n}: E {rec.get('epoch_block')} spec {rec.get('spec')} exact-budget {rec.get('byte_exact_exact_budgets')} "
              f"pinned {rec.get('byte_exact')} {rec.get('error', '')}", flush=True)
    merged.setdefault("shards", []).append({"shard": "retry-failed", "started": started,
                                            "finished": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "file": str(out)})
    out.write_text(json.dumps(merged, indent=1, default=str))


def retry_lite(a):
    """--retry-lite BIN_DIR MERGED.json OUT.json [--deadline MIN] [NETUID ...]: for rows of a merged sweep that failed (or
    the netuids given), wait for each subnet's next epoch to come into the lite endpoint's state window and replay that
    epoch instead (for when the archive is too far behind to serve the epoch the sweep picked). Writes MERGED with those
    rows replaced to OUT.json; a row still failing at the deadline keeps its error."""
    bins, src, out = a[0], Path(a[1]), Path(a[2])
    deadline = time.time() + 60 * float(a[a.index("--deadline") + 1] if "--deadline" in a else 30)
    only = {int(x) for i, x in enumerate(a[3:], 3) if x.isdigit() and a[i - 1] != "--deadline"}
    merged = json.loads(src.read_text())
    idx = {s["netuid"]: i for i, s in enumerate(merged["subnets"])}
    remaining = {n for n, i in idx.items() if (n in only) or (not only and "error" in merged["subnets"][i])}
    dumps = out.parent / "dumps"; dumps.mkdir(parents=True, exist_ok=True)
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    _, flags, lkeys = asyncio.run(sweep_state())
    fails = {}
    print(f"waiting for the next lite-window epoch of {sorted(remaining)}", flush=True)
    while remaining and time.time() < deadline:
        try:
            h, last = lite_heads({n: lkeys[n] for n in remaining})
        except Exception as ex:  # noqa: BLE001
            print(f"lite head read failed ({str(ex)[:100]})", flush=True); time.sleep(20); continue
        age = {n: h - last[n] for n in remaining if n in last}
        inwin = sorted((n for n in age if LITE_MIN_AGE <= age[n] <= LITE_MAX_AGE and fails.get(n, 0) < 3), key=lambda n: -age[n])
        if not inwin:
            time.sleep(12); continue
        n = inwin[0]
        rec = {"netuid": n, "retry_of": merged["subnets"][idx[n]].get("error", "")[:200], "retried_at_head": h}
        t0 = time.time()
        try:
            os.environ["YUMA_DUMP_LITE"] = "0"
            d = N.dump(n, last[n], N.LITE)
            rec["dump_seconds"] = round(time.time() - t0, 2)
            p = dumps / f"sn{n}_{d['epoch_block']}.json.gz"
            N.save(d, p); rec["dump_file"] = str(p)
            replay_into(rec, d, bins, out.parent / "runs" / f"sn{n}")
        except Exception as ex:  # noqa: BLE001
            fails[n] = fails.get(n, 0) + 1
            print(f"sn{n}: lite dump failed ({str(ex)[:120]})", flush=True); time.sleep(5); continue
        merged["subnets"][idx[n]] = rec; remaining.discard(n)
        print(f"sn{n}: E {rec.get('epoch_block')} spec {rec.get('spec')} exact-budget {rec.get('byte_exact_exact_budgets')} "
              f"pinned {rec.get('byte_exact')}  [{len(remaining)} left]", flush=True)
        out.write_text(json.dumps(merged, indent=1, default=str))
    for n in remaining:
        merged["subnets"][idx[n]]["error"] = (merged["subnets"][idx[n]].get("error", "") + "; its next epoch did not reach the lite "
                                              "window before the retry deadline")[:500]
    merged.setdefault("shards", []).append({"shard": "retry-lite", "started": started,
                                            "finished": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "file": str(out)})
    out.write_text(json.dumps(merged, indent=1, default=str))
    print("done", flush=True)


def main():
    a = sys.argv[1:]
    if "--retry-lite" in a:
        return retry_lite([x for x in a if x != "--retry-lite"])
    if "--retry-failed" in a:
        return retry_failed([x for x in a if x != "--retry-failed"])
    if "--rereplay" in a:
        return rereplay([x for x in a if x != "--rereplay"])
    if "--all" in a:
        rest = [x for i, x in enumerate(a) if x not in ("--all", "--at") and (i == 0 or a[i - 1] not in ("--at",))]
        return sweep(rest)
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
