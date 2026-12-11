"""Native engine: replay a finney subnet epoch with subtensor's own Rust epoch code.

Pipeline: dump() reads, from a public finney node, the raw storage that epoch_with_mechanism_budgets reads
(state at E-1; revealed weights at E on commit-reveal subnets), the budgets, and what the chain stored at E
(output vectors, Bonds, the IncentiveAlphaEmittedToMiners events). write_input() turns that into the runner's
text input. run() executes the runner (pallet-subtensor's test binary built at the runtime's git tag, see
native/BUILD.md) with optional storage overrides and a captured log trace. compare() checks the replay
against the chain byte for byte; uid_trace() gives one UID's values at every log point with file:line.

The chain-reading part needs the bittensor SDK (11.3.x); the rest is stdlib only.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ARCHIVE = "wss://archive.chain.opentensor.ai:443"
LITE = "wss://entrypoint-finney.opentensor.ai:443"
PIPELINE = int(os.environ.get("YUMA_DUMP_PIPELINE", "6"))  # requests in flight on the one dump socket
LITE_WINDOW = 170  # blocks: an epoch this recent is read from the lite endpoint (state kept ~256 blocks)
P = "SubtensorModule"
MECH_STRIDE = 4096  # NetUidStorageIndex = mech_id * 4096 + netuid
TEST_NAME = "tests::replay_harness::replay_harness"
REPO = Path(__file__).resolve().parent.parent
BIN_DIR = Path(os.environ.get("YUMA_NATIVE_BIN_DIR",
                              "/bulk2/runs/hackathons-pipeline/events/hackquest-2026-bittensor-global-hackathon/native-bin"))

# Outputs the epoch writes (compared against the chain at E)
OUT_NETUID = ("Dividends", "Emission", "ValidatorTrust", "Consensus", "ValidatorPermit", "Active", "StakeWeight")
OUT_INDEX = ("Incentive", "ConsensusByMechanism")
WIDTH = {"Incentive": 2, "ConsensusByMechanism": 2, "Dividends": 2, "Emission": 8, "ValidatorTrust": 2,
         "Consensus": 2, "StakeWeight": 2, "ValidatorPermit": 1, "Active": 1}
# NetUid-prefixed maps the epoch does not read (serving info, legacy CRV3 commits, EVM links): not dumped, to keep
# the read count down. Everything else keyed by NetUid / NetUidStorageIndex is read in full. The pending commits in
# WeightCommits and TimelockedWeightCommits ARE read: on a commit-reveal subnet the epoch masks a validator's weights
# to every UID registered after that validator's earliest pending commit (run_epoch.rs, "Commit-reveal column mask").
SKIP_SCAN = {"Axons", "Prometheus", "NeuronCertificates", "Services", "CRV3WeightCommits",
             "CRV3WeightCommitsV2", "AssociatedEvmAddress", "AssociatedUidsByEvmAddress"}


# ----------------------------------------------------------------------------------------------- SCALE helpers
def compact(b: bytes, i: int = 0) -> tuple[int, int]:
    m = b[i] & 3
    if m == 0: return b[i] >> 2, i + 1
    if m == 1: return int.from_bytes(b[i:i + 2], "little") >> 2, i + 2
    if m == 2: return int.from_bytes(b[i:i + 4], "little") >> 2, i + 4
    n = (b[i] >> 2) + 4
    return int.from_bytes(b[i + 1:i + 1 + n], "little"), i + 1 + n


def enc_compact(n: int) -> bytes:
    if n < 1 << 6: return bytes([n << 2])
    if n < 1 << 14: return ((n << 2) | 1).to_bytes(2, "little")
    if n < 1 << 30: return ((n << 2) | 2).to_bytes(4, "little")
    raw = n.to_bytes((n.bit_length() + 7) // 8, "little")
    return bytes([((len(raw) - 4) << 2) | 3]) + raw


def vec(hexs: str | None, width: int) -> list[int] | None:
    if hexs is None: return None
    b = bytes.fromhex(hexs[2:] if hexs.startswith("0x") else hexs)
    if not b: return []
    n, i = compact(b)
    return [int.from_bytes(b[i + k * width:i + (k + 1) * width], "little") for k in range(n)]


def pairs(hexs: str | None) -> list[tuple[int, int]]:
    """Vec<(u16, u16)> (Weights / Bonds rows)."""
    if not hexs: return []
    b = bytes.fromhex(hexs[2:] if hexs.startswith("0x") else hexs)
    n, i = compact(b)
    return [(int.from_bytes(b[i + 4 * k:i + 4 * k + 2], "little"), int.from_bytes(b[i + 4 * k + 2:i + 4 * k + 4], "little"))
            for k in range(n)]


def drop_commits_from(value: bytes, block: int) -> str | None:
    """TimelockedWeightCommits value VecDeque<(AccountId, commit_block u64, BoundedVec<u8>, round u64)> without the
    entries committed at or after `block` (raw hex; None when nothing is left, i.e. the key is absent)."""
    n, i = compact(value)
    kept = []
    for _ in range(n):
        s = i
        cb = int.from_bytes(value[i + 32:i + 40], "little")
        ln, i = compact(value, i + 40)
        i += ln + 8
        if cb < block: kept.append(value[s:i])
    return (enc_compact(len(kept)) + b"".join(kept)).hex() if kept else None


def enc_pairs(row) -> str:
    return (enc_compact(len(row)) + b"".join(int(a).to_bytes(2, "little") + int(v).to_bytes(2, "little") for a, v in row)).hex()


def _rotl(x, r): return ((x << r) | (x >> (64 - r))) & 0xFFFFFFFFFFFFFFFF


def xxh64(b: bytes, seed: int = 0) -> int:
    M = 0xFFFFFFFFFFFFFFFF
    P1, P2, P3, P4, P5 = 11400714785074694791, 14029467366897019727, 1609587929392839161, 9650029242287828579, 2870177450012600261
    rd = lambda a, x: _rotl((a + x * P2) & M, 31) * P1 & M
    n, i = len(b), 0
    if n >= 32:
        v = [(seed + P1 + P2) & M, (seed + P2) & M, seed, (seed - P1) & M]
        while i + 32 <= n:
            for j in range(4): v[j] = rd(v[j], int.from_bytes(b[i + 8 * j:i + 8 * j + 8], "little"))
            i += 32
        h = (_rotl(v[0], 1) + _rotl(v[1], 7) + _rotl(v[2], 12) + _rotl(v[3], 18)) & M
        for x in v: h = ((h ^ rd(0, x)) * P1 + P4) & M
    else:
        h = (seed + P5) & M
    h = (h + n) & M
    while i + 8 <= n:
        h = (_rotl(h ^ rd(0, int.from_bytes(b[i:i + 8], "little")), 27) * P1 + P4) & M; i += 8
    if i + 4 <= n:
        h = (_rotl(h ^ (int.from_bytes(b[i:i + 4], "little") * P1 & M), 23) * P2 + P3) & M; i += 4
    while i < n:
        h = _rotl(h ^ (b[i] * P5 & M), 11) * P1 & M; i += 1
    h ^= h >> 33; h = h * P2 & M; h ^= h >> 29; h = h * P3 & M; h ^= h >> 32
    return h


def _hash(name: str, data: bytes) -> bytes:
    if name == "Identity": return data
    if name == "Blake2_128Concat": return hashlib.blake2b(data, digest_size=16).digest() + data
    if name == "Twox64Concat": return xxh64(data).to_bytes(8, "little") + data
    raise ValueError(f"hasher {name} not supported")


_INT = {"u8": 1, "u16": 2, "u32": 4, "u64": 8, "u128": 16, "NetUid": 2, "NetUidStorageIndex": 2, "MechId": 1}


def _enc_param(t: str, v) -> bytes:
    if t in _INT: return int(v).to_bytes(_INT[t], "little")
    if t == "AccountId32": return bytes.fromhex(v[2:] if str(v).startswith("0x") else v)
    raise ValueError(f"param type {t} not supported")


def storage_key(d: dict, name: str, params=()) -> str:
    """Raw storage key of SubtensorModule::name(params), from the item table recorded in the dump."""
    it = d["items"][name]
    k = bytes.fromhex(it["prefix"][2:])
    for t, h, v in zip(it["params"], it["hashers"], params):
        k += _hash(h, _enc_param(t, v))
    return "0x" + k.hex()


def enc_value(d: dict, name: str, value) -> str:
    """SCALE-encode a simple value (ints, bool) for item `name`; anything else: pass raw hex (str starting 0x)."""
    if isinstance(value, str) and value.startswith("0x"): return value
    t = d["items"][name]["value"]
    if t == "bool": return "0x01" if value else "0x00"
    if t in _INT: return "0x" + int(value).to_bytes(_INT[t], "little").hex()
    raise ValueError(f"{name}: value type {t} needs raw hex")


# ------------------------------------------------------------------------------------------------------ dump
class _Reuse:
    """An open SubstrateConnection used as a context manager without closing it (several dumps on one socket)."""
    def __init__(self, c): self.c = c
    async def __aenter__(self): return self.c
    async def __aexit__(self, *exc): return False


async def _dump(netuid: int, E: int | None, url: str, log, conn=None) -> dict:
    from bittensor._transport.interface import SubstrateConnection

    t_start = time.time()
    ncalls = [0]
    async with (SubstrateConnection(url) if conn is None else _Reuse(conn)) as c:
        S = c._session

        async def fresh(method, params, endpoint):
            """One request on a new socket: the archive is load-balanced over backends with different heads, and a
            new connection usually lands on one that knows the block."""
            import websockets
            async with websockets.connect(endpoint, max_size=2 ** 28, open_timeout=30) as ws:
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}))
                r = json.loads(await asyncio.wait_for(ws.recv(), timeout=90))
            if "error" in r: raise RuntimeError(str(r["error"]))
            return r["result"]

        async def rq(method, params):
            for attempt in range(8):
                try:
                    ncalls[0] += 1
                    if attempt == 0:
                        return await asyncio.wait_for(S.request(method, params), timeout=90)
                    return await fresh(method, params, url if attempt % 3 else (ARCHIVE if url == LITE else LITE))
                except Exception as ex:  # rate limit / backend without the block / hung socket: retry on a new socket
                    wait = 0 if attempt == 0 else min(120, 5 * 2 ** (attempt - 1))
                    log(f"rpc {method} failed ({str(ex)[:120]}), retry in {wait}s")
                    await asyncio.sleep(wait)
            raise RuntimeError(f"rpc {method} failed 8 times")

        if E is None and url != LITE:
            # Prefer the lite (pruning) endpoint when the latest epoch is still inside its ~256-block state window:
            # one consistent set of recent-state nodes, no archive backends that lag or have discarded the state,
            # and no historical-work rate limit.
            try:
                import websockets
                codec_l = await c._runtimes.codec_at(await rq("chain_getFinalizedHead", []))  # key layout only
                kl = "0x" + codec_l.storage_key(codec_l.storage_entry(P, "LastMechansimStepBlock"), [netuid]).hex()
                async with websockets.connect(LITE, max_size=2 ** 24, open_timeout=30) as ws:  # one socket: the lite
                    async def lq(method, params):                                           # endpoint rate-limits connects
                        await ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}))
                        r = json.loads(await asyncio.wait_for(ws.recv(), timeout=60))
                        if "error" in r: raise RuntimeError(str(r["error"]))
                        return r["result"]
                    lhead = int((await lq("chain_getHeader", []))["number"], 16)
                    lh = await lq("chain_getBlockHash", [lhead - 2])
                    rl = await lq("state_queryStorageAt", [[kl], lh])
                El = int.from_bytes(bytes.fromhex(rl[0]["changes"][0][1][2:]), "little")
                if 3 <= lhead - El <= LITE_WINDOW:
                    log(f"sn{netuid}: epoch {El} is {lhead - El} blocks old, reading it from the lite endpoint")
                    return await _dump(netuid, El, LITE, log)
            except Exception as ex:
                log(f"lite probe failed ({str(ex)[:120]}), using the archive")
        if E is None:
            # The public archive routes calls over backends whose heads differ by hundreds of blocks; take the latest
            # epoch as of the lowest head seen, so every backend can serve E-2..E+1.
            nums = []
            for _ in range(10):
                hdr = await rq("chain_getHeader", [])
                nums.append(int(hdr["number"], 16))
            safe = min(nums) - 100
            head = await rq("chain_getBlockHash", [safe])
            codec0 = await c._runtimes.codec_at(head)
            e0 = codec0.storage_entry(P, "LastMechansimStepBlock")
            k0 = "0x" + codec0.storage_key(e0, [netuid]).hex()
            r0 = await rq("state_queryStorageAt", [[k0], head])
            E = int.from_bytes(bytes.fromhex(r0[0]["changes"][0][1][2:]), "little")
        labs = (("E-2", E - 2), ("E-1", E - 1), ("E", E), ("E+1", E + 1))
        hashes = dict(zip([lab for lab, _ in labs], await asyncio.gather(*(rq("chain_getBlockHash", [b]) for _, b in labs))))
        if hashes["E+1"] is None:
            raise RuntimeError(f"block {E + 1} not produced yet")
        hb, he = hashes["E-1"], hashes["E"]
        spec_b = (await rq("state_getRuntimeVersion", [hb]))["specVersion"]
        spec_e = (await rq("state_getRuntimeVersion", [he]))["specVersion"]
        codec = await c._runtimes.codec_at(hb)
        rt = codec._rt
        tname = lambda t: rt.type_name_of(int(str(t).split("::")[1])) if "::" in str(t) else str(t)
        pallet = [x for x in rt.metadata_ir()["pallets"] if x["name"] == P][0]

        async def get_many(keys, h, chunk=800):
            out = {}
            for i in range(0, len(keys), chunk):
                r = await rq("state_queryStorageAt", [keys[i:i + chunk], h])
                for g in r or []:
                    for k, v in g["changes"]:
                        out[k] = v
            return out

        async def scan(prefix, h):
            keys, start = [], prefix
            while True:
                page = await rq("state_getKeysPaged", [prefix, 1000, start, h]) or []
                keys += page
                if len(page) < 1000: break
                start = page[-1]
            return keys

        items, entries = {}, {}
        for s in pallet["storage"]:
            nm = s["name"]
            e = codec.storage_entry(P, nm)
            entries[nm] = e
            items[nm] = {"prefix": "0x" + codec.storage_key(e, []).hex()[:64], "params": [tname(t) for t in e.param_types],
                         "hashers": list(e.param_hashers), "value": tname(e.value_type), "modifier": e.modifier}

        def key(nm, params):
            return "0x" + codec.storage_key(entries[nm], params).hex()

        mraw = await get_many([key("MechanismCountCurrent", [netuid])], hb)
        mv = list(mraw.values())[0] if mraw else None
        mcount = int.from_bytes(bytes.fromhex(mv[2:]), "little") if mv else 1
        mcount = max(1, mcount)
        mech_idx = [m * MECH_STRIDE + netuid for m in range(mcount)]

        exact, scans, acct2, acct1, skipped = {}, [], [], [], []
        for nm, it in items.items():
            pt, dflt = it["params"], (entries[nm].default_bytes.hex() if it["modifier"] == "Default" else None)
            if not pt:
                exact[key(nm, [])] = dflt
            elif pt[0] in ("NetUid", "NetUidStorageIndex"):
                ids = [netuid] if pt[0] == "NetUid" else mech_idx
                for i in ids:
                    k = key(nm, [i])
                    if len(pt) == 1: exact[k] = dflt
                    elif nm in SKIP_SCAN: skipped.append(nm)
                    else: scans.append((nm, k))
            elif pt == ["AccountId32", "NetUid"]: acct2.append(nm)
            elif pt == ["AccountId32"]: acct1.append(nm)
            else: skipped.append(nm)
        stats = {}
        kv = {}
        got = await get_many(list(exact), hb)
        for k, dflt in exact.items():
            v = got.get(k)
            if v is not None: kv[k] = v[2:]
            elif dflt is not None: kv[k] = dflt   # absent ValueQuery item: the mainnet default
        stats["exact_keys"] = len(exact)
        sem = asyncio.Semaphore(PIPELINE)

        async def scan_read(nm, pre):  # one map: its keys, then its values (maps are read side by side, PIPELINE at a time)
            async with sem:
                ks = await scan(pre, hb)
                return nm, ks, ((await get_many(ks, hb)) if ks else {})
        for nm, ks, vals in await asyncio.gather(*(scan_read(nm, pre) for nm, pre in scans)):
            kv.update({k: v[2:] for k, v in vals.items() if v is not None})
            stats[nm] = stats.get(nm, 0) + len(ks)
        # subnet hotkeys (uid order) and their parents / children: stake inheritance reads them
        n = int.from_bytes(bytes.fromhex(kv.get(key("SubnetworkN", [netuid]), "0000")), "little")
        kpre = key("Keys", [netuid])
        uid_hk = {}
        for k, v in kv.items():
            if k.startswith(kpre) and len(k) == len(kpre) + 4:
                uid_hk[int.from_bytes(bytes.fromhex(k[-4:]), "little")] = v
        hotkeys = [uid_hk.get(u) for u in range(n)]
        extra = set()
        for nm in ("ParentKeys", "ChildKeys"):
            ks = [key(nm, ["0x" + h, netuid]) for h in hotkeys if h]
            for v in (await get_many(ks, hb)).values():
                if not v: continue
                b = bytes.fromhex(v[2:]); cnt, i = compact(b)
                for _ in range(cnt):
                    extra.add(b[i + 8:i + 40].hex()); i += 40
        allhk = sorted({h for h in hotkeys if h} | extra)
        stats["hotkeys"] = len([h for h in hotkeys if h]); stats["extra_hotkeys"] = len(extra - set(hotkeys))
        ks = [key(nm, ["0x" + h, nn]) for nm in acct2 for h in allhk for nn in sorted({netuid, 0})]
        ks += [key(nm, ["0x" + h]) for nm in acct1 for h in allhk]
        vals = await get_many(ks, hb)
        kv.update({k: v[2:] for k, v in vals.items() if v is not None})
        stats["account_keys"] = len(ks); stats["account_keys_present"] = sum(1 for v in vals.values() if v is not None)

        # chain events at E: reveals that ran in on_initialize before the epoch, and the miner payout events
        ev = await asyncio.wait_for(c.query("System", "Events", [], he), timeout=120)
        reveal_hk, miner_events, ev_names = set(), {}, {}
        def hexacct(a):
            if isinstance(a, (bytes, bytearray)): return bytes(a).hex()
            if isinstance(a, (list, tuple)) and len(a) == 32 and all(isinstance(x, int) for x in a): return bytes(a).hex()
            if isinstance(a, str) and a.startswith("0x"): return a[2:]
            if isinstance(a, str): return c.ss58_decode(a) if hasattr(c, "ss58_decode") else a
            return str(a)
        for x in ev or []:
            if x.get("module_id") != P: continue
            eid = x.get("event_id"); attrs = x.get("attributes")
            if eid == "TimelockedWeightsRevealed":
                a = list(attrs.values()) if isinstance(attrs, dict) else list(attrs)
                if int(a[0]) in mech_idx: reveal_hk.add(hexacct(a[1]).removeprefix("0x"))
            elif eid == "IncentiveAlphaEmittedToMiners":
                idx = int(attrs["netuid"]) if isinstance(attrs, dict) else int(attrs[0])
                if idx in mech_idx:
                    em = attrs["emissions"] if isinstance(attrs, dict) else attrs[1]
                    miner_events[str(idx)] = [int(z) for z in em]
            if eid: ev_names[eid] = ev_names.get(eid, 0) + 1
        # revealed rows: Weights row and LastUpdate entry as they stood after the reveal at E (before the epoch)
        revealed = []
        if reveal_hk:
            hk_uid = {h: u for u, h in enumerate(hotkeys) if h}
            uids = sorted(hk_uid[h] for h in reveal_hk if h in hk_uid)
            for idx in mech_idx:
                wk = [key("Weights", [idx, u]) for u in uids]
                lk = key("LastUpdate", [idx])
                at_e = await get_many(wk + [lk], he)
                for k in wk:
                    v = at_e.get(k)
                    if v is not None: kv[k] = v[2:]
                    else: kv.pop(k, None)
                lu_e, lu_b = vec(at_e.get(lk), 8) or [], vec("0x" + kv.get(lk, "00"), 8) or []
                for u in uids:
                    if u < len(lu_e) and u < len(lu_b): lu_b[u] = lu_e[u]
                kv[lk] = (enc_compact(len(lu_b)) + b"".join(x.to_bytes(8, "little") for x in lu_b)).hex()
            revealed = uids
        stats["revealed_at_E"] = len(revealed)

        # pending timelocked commits as the epoch sees them. The reveal in on_initialize at E (before the epoch) removes
        # the revealed and expired entries, so they are read at E, minus the entries that extrinsics in block E added
        # (commit_block >= E). WeightCommits (v2) is not touched by on_initialize: it stays as read at E-1 above.
        ncommits = 0
        for idx in mech_idx:
            pre = key("TimelockedWeightCommits", [idx])
            for k in [k for k in kv if k.startswith(pre)]: del kv[k]
            ks = await scan(pre, he)
            for k, v in ((await get_many(ks, he)) if ks else {}).items():
                kept = drop_commits_from(bytes.fromhex(v[2:]), E) if v else None
                if kept is not None:
                    kv[k] = kept; ncommits += compact(bytes.fromhex(kept))[0]
        stats["timelocked_commits_pending_at_epoch"] = ncommits

        # what the chain stored at E
        out_keys = {f"{nm}[{i}]": key(nm, [i]) for i in mech_idx for nm in OUT_INDEX}
        out_keys.update({nm: key(nm, [netuid]) for nm in OUT_NETUID})
        got_e = await get_many(list(out_keys.values()), he)
        chain_out = {nm: (got_e[k][2:] if got_e.get(k) else None) for nm, k in out_keys.items()}
        outp = {f"Bonds[{i}]": key("Bonds", [i]) for i in mech_idx}
        async def outp_read(nm, pre):
            async with sem:
                ks = await scan(pre, he)
                return nm, ((await get_many(ks, he)) if ks else {})
        chain_outp = {nm: {k: v[2:] for k, v in vals.items() if v is not None}
                      for nm, vals in await asyncio.gather(*(outp_read(nm, pre) for nm, pre in outp.items()))}

        # budgets: Pending* at E-1 plus one block's increment (read at E+1: drained to 0 at E, E+1 adds one block)
        pnames = ("PendingServerEmission", "PendingValidatorEmission", "PendingRootAlphaDivs", "PendingOwnerCut")
        plabs = ("E-2", "E-1", "E", "E+1")
        pgot = dict(zip(plabs, await asyncio.gather(*(get_many([key(nm, [netuid]) for nm in pnames], hashes[lab]) for lab in plabs))))
        pend = {}
        for nm in pnames:
            k = key(nm, [netuid]); pend[nm] = {}
            for lab in plabs:
                v = pgot[lab].get(k)
                pend[nm][lab] = int.from_bytes(bytes.fromhex(v[2:]), "little") if v else 0
        inc = lambda nm: pend[nm]["E+1"]
        budgets = {"miner": pend["PendingServerEmission"]["E-1"] + inc("PendingServerEmission"),
                   "local": pend["PendingValidatorEmission"]["E-1"] + inc("PendingValidatorEmission"),
                   "root": pend["PendingRootAlphaDivs"]["E-1"] + inc("PendingRootAlphaDivs"),
                   "increment_E+1_equals_E-1": all(pend[nm]["E-1"] - pend[nm]["E-2"] == pend[nm]["E+1"]
                                                   for nm in ("PendingServerEmission", "PendingValidatorEmission", "PendingRootAlphaDivs"))}
        # inputs of the per-block emission split in run_coinbase (emit_to_subnets) around E, raw, for the exact budget
        # derivation (budgets_exact): alpha_out of the block, the subnet's emission weight vector, RootProp (root
        # proportion written in on_initialize step 6), the issuance parts and root TAO behind it, the TAO weight.
        cb_items = [(P, "SubnetAlphaOutEmission", [netuid]), (P, "RootProp", [netuid]), (P, "SubnetEmissionWeights", [netuid]),
                    (P, "SubnetAlphaIn", [netuid]), (P, "SubnetAlphaOut", [netuid]), (P, "SubnetTAO", [0]), (P, "TaoWeight", []),
                    (P, "SubnetAlphaInEmission", [netuid]), (P, "SubnetTaoInEmission", [netuid]), (P, "SubnetExcessTao", [netuid]),
                    (P, "SubnetGammaEmission", [netuid]), (P, "PendingGammaEmission", [netuid]),
                    ("Swap", "BalancerAlphaReservoir", [netuid]), ("Swap", "BalancerTaoReservoir", [netuid])]
        cb_keys = {}
        for pal, nm, prm in cb_items:
            try: cb_keys[nm] = "0x" + codec.storage_key(codec.storage_entry(pal, nm), prm).hex()
            except Exception: pass  # noqa: BLE001,E701 - item not in this runtime
        try:
            cgot = dict(zip(plabs, await asyncio.gather(*(get_many(list(cb_keys.values()), hashes[lab]) for lab in plabs))))
            coinbase_raw = {nm: {lab: cgot[lab].get(k) for lab in plabs} for nm, k in cb_keys.items()}
        except Exception as ex:  # noqa: BLE001 - optional: the pinned budget path still works without it
            coinbase_raw = {"error": f"{type(ex).__name__}: {str(ex)[:200]}"}

        def flag(nm, w=1, dflt=0):
            v = kv.get(key(nm, [netuid]))
            return int.from_bytes(bytes.fromhex(v), "little") if v else dflt
        flags = {"yuma3": bool(flag("Yuma3On")), "liquid_alpha": bool(flag("LiquidAlphaOn")),
                 "commit_reveal": bool(flag("CommitRevealWeightsEnabled")), "mech_count": mcount, "n": n,
                 "tempo": flag("Tempo"), "kappa": flag("Kappa")}
        return {"format": "yuma-native-dump/1", "netuid": netuid, "epoch_block": E, "block_hashes": hashes,
                "spec_E-1": spec_b, "spec_E": spec_e, "mech_idx": mech_idx, "flags": flags, "budgets": budgets,
                "pending": pend, "coinbase_raw": coinbase_raw, "hotkeys": hotkeys, "revealed_uids_at_E": revealed, "kv": kv, "out_keys": out_keys,
                "outp_prefixes": outp, "chain_at_E": chain_out, "chain_maps_at_E": chain_outp,
                "chain_miner_events": miner_events, "event_counts_at_E": ev_names, "items": items,
                "not_read": sorted(set(skipped)), "stats": stats, "rpc_calls": ncalls[0], "url": url,
                "dump_seconds": round(time.time() - t_start, 2),
                "read_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


def dump_many(netuid: int, epochs: list[int], on_done, url: str = ARCHIVE, log=None) -> None:
    """Dump several epochs of one subnet one after another on ONE archive connection (a new archive handshake can take
    10 s or more when it is busy). on_done(E, dump, error) is called as each finishes. A recent epoch goes through
    dump() and its lite-endpoint route instead."""
    log = log or (lambda m: print(m, file=sys.stderr, flush=True))
    from bittensor._transport.interface import SubstrateConnection
    lite = [E for E in epochs if _recent(E, log)] if url == ARCHIVE and os.environ.get("YUMA_DUMP_LITE", "1") == "1" else []

    async def go():
        conn = None
        try:
            for E in epochs:
                try:
                    if E in lite:
                        d = await _dump(netuid, E, LITE, log)
                    else:
                        if conn is None:
                            conn = SubstrateConnection(url); await conn.__aenter__()
                        d = await _dump(netuid, E, url, log, conn=conn)
                    on_done(E, d, None)
                except Exception as ex:  # noqa: BLE001 - reported per epoch; the caller retries with dump()
                    on_done(E, None, ex)
        finally:
            if conn is not None:
                try: await conn.__aexit__(None, None, None)
                except Exception: pass  # noqa: BLE001,E701
    asyncio.run(go())


def _recent(E: int, log) -> bool:
    """True when epoch block E is still inside the lite endpoint's state window."""
    try:
        from websockets.sync.client import connect
        with connect(LITE, max_size=2 ** 24, open_timeout=10) as ws:
            ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "chain_getHeader", "params": []}))
            lhead = int(json.loads(ws.recv(timeout=10))["result"]["number"], 16)
        return 3 <= lhead - E <= LITE_WINDOW
    except Exception as ex:  # noqa: BLE001 - the archive serves every block anyway
        log(f"lite probe failed ({str(ex)[:120]}), using the archive")
        return False


def dump(netuid: int, epoch_block: int | None = None, url: str = ARCHIVE, log=None) -> dict:
    """Read everything one subnet epoch needs. Latest epoch when epoch_block is None."""
    log = log or (lambda m: print(m, file=sys.stderr, flush=True))
    if epoch_block is not None and url == ARCHIVE and os.environ.get("YUMA_DUMP_LITE", "1") == "1" and _recent(epoch_block, log):
        # A recent epoch is still in the lite (pruning) endpoint's state window: read it there, away from the archive's
        # historical-work rate limit.
        log(f"sn{netuid}: epoch {epoch_block} is recent, reading it from the lite endpoint")
        url = LITE
    return asyncio.run(_dump(netuid, epoch_block, url, log))


def save(d: dict, path: str | Path) -> Path:
    path = Path(path)
    with gzip.open(path, "wt") as f: json.dump(d, f, separators=(",", ":"))
    return path


def load(path: str | Path) -> dict:
    with gzip.open(path, "rt") as f: return json.load(f)


# --------------------------------------------------------------------------------------------------- runner
def write_input(d: dict, path: str | Path) -> Path:
    path = Path(path)
    b = d["budgets"]
    with open(path, "w") as f:
        f.write(f"netuid {d['netuid']}\nblock {d['epoch_block']}\nbudgets {b['miner']} {b['local']} {b['root']}\n")
        for k, v in d["kv"].items(): f.write(f"kv {k} {v}\n")
        for nm, k in d["out_keys"].items(): f.write(f"out {nm} {k}\n")
        for nm, k in d["outp_prefixes"].items(): f.write(f"outp {nm} {k}\n")
    return path


def make_overrides(d: dict, weights: dict | None = None, values: dict | None = None, raw: dict | None = None,
                   delete: list | None = None, budgets: tuple | None = None, mech: int = 0) -> list[str]:
    """Counterfactual storage changes, applied after the recorded state and before the epoch.
    weights: {uid: [(dest_uid, u16 weight), ...]} replaces that validator's row ([] / None removes it);
    values: {"Kappa": 32767, ("Yuma3On",): True, ("TotalHotkeyAlpha", hk_hex, netuid): 123} - a bare name is keyed
    by the subnet; raw: {key_hex: value_hex}; delete: [key_hex]; budgets: (miner, local, root) rao."""
    idx = d["mech_idx"][mech]
    lines = []
    for uid, row in (weights or {}).items():
        k = storage_key(d, "Weights", (idx, int(uid)))
        lines.append(f"kv {k} {enc_pairs(sorted(row))}" if row else f"del {k}")
    for name, v in (values or {}).items():
        if isinstance(name, tuple): name, params = name[0], name[1:]
        else:
            pt = d["items"][name]["params"]
            params = () if not pt else ((idx,) if pt[0] == "NetUidStorageIndex" else (d["netuid"],))
        lines.append(f"kv {storage_key(d, name, params)} {enc_value(d, name, v)[2:]}")
    for k, v in (raw or {}).items(): lines.append(f"kv {k} {v.removeprefix('0x')}")
    for k in delete or []: lines.append(f"del {k}")
    if budgets: lines.append("budgets {} {} {}".format(*budgets))
    return lines


def _native_json(name: str) -> dict | None:
    """native/<name> from the checkout, or the copy installed with the package (yumareplay.native_data)."""
    p = REPO / "native" / name
    if p.exists():
        return json.loads(p.read_text())
    try:
        from importlib import resources
        f = resources.files("yumareplay.native_data") / name
        return json.loads(f.read_text()) if f.is_file() else None
    except (ModuleNotFoundError, FileNotFoundError):
        return None


def spec_tags() -> dict:
    return _native_json("spec_tags.json") or {"transitions": [], "tags": {}}


def spec_for_block(block: int) -> int | None:
    """Spec that executed `block`, from native/spec_tags.json (None outside the recorded window)."""
    for r in spec_tags().get("ranges", []):
        if r["first_block"] <= block and (r["last_block"] is None or block <= r["last_block"]):
            return None if r.get("starts_before_window") and block == r["first_block"] else r["spec"]
    return None


def tag_for_spec(spec: int) -> str:
    t = spec_tags().get("tags", {}).get(str(spec))
    return t["tag"] if isinstance(t, dict) else (t or f"v{spec}")


# ------------------------------------------------------------------------------------------- runner binaries
# Where a runner comes from, in order: $YUMA_NATIVE_BIN_DIR/<tag>/replay-runner (the hosted app, or a local build),
# the user cache ~/.cache/yumareplay/runners/<tag>/replay-runner, or a download of the prebuilt asset from the GitHub
# release named in native/runners.json, checked against the sha256 pinned there (asset and unpacked binary).
RUNNER_CACHE = Path(os.environ.get("YUMA_RUNNER_CACHE") or Path.home() / ".cache" / "yumareplay" / "runners")


class RunnerUnavailable(RuntimeError):
    """No native runner for this runtime tag on this machine and none could be fetched (the reason is the message)."""


def runners_manifest() -> dict:
    return _native_json("runners.json") or {"runners": {}}


def _cached_runner(tag: str) -> Path:
    return RUNNER_CACHE / tag / "replay-runner"


def runner_path(tag: str) -> Path:
    """The runner for `tag` if one is on this machine (bin dir, then user cache); else where a download would go."""
    p = BIN_DIR / tag / "replay-runner"
    return p if p.exists() else _cached_runner(tag)


def platform_problem(min_glibc: str = "2.39") -> str | None:
    """Why the prebuilt runners cannot run here (None when they can): they are linux x86_64 binaries needing glibc 2.39+."""
    import platform
    if sys.platform != "linux" or platform.machine().lower() not in ("x86_64", "amd64"):
        return f"prebuilt runners are linux x86_64 only; this is {sys.platform} {platform.machine()}"
    try:
        lib, ver = os.confstr("CS_GNU_LIBC_VERSION").split()
    except (ValueError, OSError, AttributeError):
        return "prebuilt runners need glibc; this system's C library is not glibc"
    if tuple(int(x) for x in ver.split(".")[:2]) < tuple(int(x) for x in min_glibc.split(".")[:2]):
        return f"prebuilt runners need glibc {min_glibc}+; this system has {ver}"
    return None


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_runner(tag: str, log=None) -> Path:
    """Path of a runnable runner for `tag`, downloading and verifying the release asset if needed.
    Raises RunnerUnavailable with the reason when there is none."""
    import urllib.request
    p = runner_path(tag)
    if p.exists():
        return p
    log = log or (lambda m: print(m, file=sys.stderr, flush=True))
    man = runners_manifest()
    ent = man.get("runners", {}).get(tag)
    if ent is None:
        raise RunnerUnavailable(f"no prebuilt runner for {tag} in native/runners.json (build one: native/build.sh {tag})")
    if os.environ.get("YUMA_NO_RUNNER_DOWNLOAD") == "1":
        raise RunnerUnavailable("runner download disabled (YUMA_NO_RUNNER_DOWNLOAD=1)")
    prob = platform_problem(man.get("min_glibc", "2.39"))
    if prob:
        raise RunnerUnavailable(prob)
    base = os.environ.get("YUMA_RUNNER_URL") or man["base_url"]
    url = base.rstrip("/") + "/" + ent["asset"]
    dst = _cached_runner(tag)
    dst.parent.mkdir(parents=True, exist_ok=True)
    gz_tmp = dst.with_name(f".{ent['asset']}.{os.getpid()}.part")
    bin_tmp = dst.with_name(f".replay-runner.{os.getpid()}.part")
    t0 = time.time()
    log(f"Downloading subtensor's epoch runner {tag} ({ent['gz_bytes'] / 1e6:.1f} MB) from {url}")
    try:
        try:
            with urllib.request.urlopen(url, timeout=60) as r, open(gz_tmp, "wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
        except Exception as ex:  # noqa: BLE001 - network, 404, file:// missing: all mean "no runner"
            raise RunnerUnavailable(f"download of {url} failed: {type(ex).__name__}: {str(ex)[:160]}") from ex
        got = _sha256(gz_tmp)
        if got != ent["gz_sha256"]:
            raise RunnerUnavailable(f"{ent['asset']}: sha256 {got[:16]}... does not match the pinned {ent['gz_sha256'][:16]}...")
        with gzip.open(gz_tmp, "rb") as g, open(bin_tmp, "wb") as f:
            while chunk := g.read(1 << 20):
                f.write(chunk)
        got = _sha256(bin_tmp)
        if got != ent["sha256"]:
            raise RunnerUnavailable(f"unpacked runner {tag}: sha256 {got[:16]}... does not match the pinned {ent['sha256'][:16]}...")
        os.chmod(bin_tmp, 0o755)
        os.replace(bin_tmp, dst)
    finally:
        for t in (gz_tmp, bin_tmp):
            t.unlink(missing_ok=True)
    log(f"Runner {tag} verified (sha256 {ent['sha256'][:16]}...) and cached at {dst} in {time.time() - t0:.1f} s")
    return dst


def parse_output(text: str) -> dict:
    o = {"out": {}, "outp": {}, "emit": {}, "events": {}, "meta": {}}
    for line in text.splitlines():
        p = line.split(" ")
        if not p or not p[0]: continue
        if p[0] == "OUT": o["out"][p[1]] = p[2] if len(p) > 2 else ""
        elif p[0] == "OUTP": o["outp"].setdefault(p[1], {})["0x" + p[2]] = p[3] if len(p) > 3 else ""
        elif p[0] == "EMIT": o["emit"][p[1]] = (int(p[2]), int(p[3]))
        elif p[0] == "EVENT":
            idx = int(re.sub(r"\D", "", p[2]))
            o["events"][str(idx)] = [int(x) for x in p[3].split(",")] if len(p) > 3 and p[3] else []
        else: o["meta"][p[0]] = " ".join(p[1:])
    return o


def run(d: dict, tag: str | None = None, overrides: list[str] | None = None, trace: bool = False,
        binary: str | Path | None = None, workdir: str | Path | None = None, timeout: int = 300) -> dict:
    """Run subtensor's epoch at `tag` (default: the tag of the spec that ran block E-1) on dump `d`."""
    tag = tag or tag_for_spec(d["spec_E-1"])
    exe = Path(binary) if binary else runner_path(tag)
    if not exe.exists() and not binary:
        try:
            exe = ensure_runner(tag)
        except RunnerUnavailable as ex:
            raise FileNotFoundError(f"no runner for {tag} at {exe}: {ex} (see native/BUILD.md)") from ex
    if not exe.exists(): raise FileNotFoundError(f"no runner for {tag} at {exe} (see native/BUILD.md)")
    wd = Path(workdir or tempfile.mkdtemp(prefix="yuma-native-"))
    wd.mkdir(parents=True, exist_ok=True)
    inp = write_input(d, wd / "input.txt")
    env = dict(os.environ, REPLAY_INPUT=str(inp), REPLAY_OUTPUT=str(wd / "output.txt"))
    if overrides:
        (wd / "overrides.txt").write_text("\n".join(overrides) + "\n")
        env["REPLAY_OVERRIDES"] = str(wd / "overrides.txt")
    if trace: env["REPLAY_TRACE"] = str(wd / "trace.log")
    t0 = time.time()
    r = subprocess.run([str(exe), TEST_NAME, "--exact", "--test-threads=1", "--nocapture"], env=env,
                       capture_output=True, text=True, timeout=timeout)
    wall_ms = round((time.time() - t0) * 1000, 1)
    if r.returncode != 0 or not (wd / "output.txt").exists():
        raise RuntimeError(f"runner {tag} failed rc={r.returncode}: {(r.stdout + r.stderr)[-2000:]}")
    o = parse_output((wd / "output.txt").read_text())
    o.update(tag=tag, binary=str(exe), wall_ms=wall_ms, epoch_ms=int(o["meta"].get("epoch_us", 0)) / 1000, workdir=str(wd))
    if trace: o["trace_path"] = str(wd / "trace.log")
    return o


_ONE = 2 ** 64 - 1
_V0 = (_ONE - (11796 * _ONE) // 65535) // 2  # default validator share: (1 - InitialSubnetOwnerCut 11796/65535) / 2, u64 parts


def _fdiv(a: int, b: int) -> int:  # U96F32 a / b on raw bits (truncating, as substrate_fixed)
    return (a << 32) // b if b else 0


def _fmul(a: int, b: int) -> int:  # U96F32 a * b on raw bits
    return (a * b) >> 32


def _wfix(w: int) -> int:  # emission_weight_to_fixed / normalize_tao_weight: parts of u64::MAX as U96F32 bits
    return _fdiv(w << 32, _ONE << 32)


def emission_split(alpha_out: int, weights: list[int], root_prop_bits: int) -> tuple[int, int, int]:
    """One block's (server, validator, root) increments to PendingServerEmission / PendingValidatorEmission /
    PendingRootAlphaDivs, as run_coinbase.rs emit_to_subnets computes them (v502): weights is the subnet's
    [burn, recycle, owner, validator, miner] vector, root_prop_bits the U96F32 root proportion at that moment."""
    a = alpha_out << 32
    x = _fmul(a, _wfix(weights[3]))
    srv = _fmul(a, _wfix(weights[4]))
    rs = min(_fmul(root_prop_bits, _wfix(_V0)), _wfix(weights[3]))  # get_root_emission_share
    r = min(_fmul(a, rs), x)
    return srv >> 32, (x - r) >> 32, r >> 32


def root_proportion_bits(alpha_issuance: int, root_tao: int, tao_weight_parts: int) -> int:
    """block_step.rs root_proportion: root_tao*TaoWeight / (root_tao*TaoWeight + alpha_issuance), U96F32 bits."""
    wrt = _fmul(root_tao << 32, _wfix(tao_weight_parts))
    return _fdiv(wrt, wrt + (alpha_issuance << 32))


def budgets_exact(d: dict) -> dict:
    """The epoch's budgets computed from storage, with no pin: Pending*(E-1) plus block E's own increment, recomputed
    the way emit_to_subnets computes it in block E before drain_pending hands the totals to the epoch.

    Block E's root share needs the subnet's alpha issuance at that moment in on_initialize: the state at E-1
    (SubnetAlphaIn + SubnetAlphaOut) plus this block's alpha injection (SubnetAlphaInEmission(E) is the part that went
    into the pool, BalancerAlphaReservoir(E) holds the rest, so reservoir(E-1) + injected = SubnetAlphaInEmission(E) +
    reservoir(E)) plus this block's alpha_out (SubnetAlphaOutEmission(E)) minus its recycle slot; root TAO
    (SubnetTAO[0]) and TaoWeight as at E-1. The same formula is checked on blocks E-1 and E+1, where the chain's own
    per-block increments (Pending* differences) are known pool by pool ("model_check")."""
    raw, pend = d.get("coinbase_raw") or {}, d.get("pending") or {}
    if not raw or "error" in raw:
        return {"local": None, "why": "dump has no coinbase inputs (dumped before they were recorded)" if not raw else raw["error"]}
    le = lambda v: int.from_bytes(bytes.fromhex(v[2:]), "little") if v else 0
    g = lambda nm, lab: le((raw.get(nm) or {}).get(lab))

    def wv(lab):
        v = (raw.get("SubnetEmissionWeights") or {}).get(lab)
        if not v: return None
        b = bytes.fromhex(v[2:]); c, j = compact(b)
        return [int.from_bytes(b[j + 8 * k:j + 8 * k + 8], "little") for k in range(c)] + [0] * 5

    def block_split(lab, prev):
        A, w = g("SubnetAlphaOutEmission", lab), wv(lab)
        if w is None: return None
        recycle = _fmul(A << 32, _wfix(w[1])) >> 32
        iss = (g("SubnetAlphaIn", prev) + g("SubnetAlphaOut", prev) + g("SubnetAlphaInEmission", lab)
               + g("BalancerAlphaReservoir", lab) + A - recycle)
        rp = root_proportion_bits(iss, g("SubnetTAO", prev), g("TaoWeight", prev))
        return emission_split(A, w, rp)

    names = ("PendingServerEmission", "PendingValidatorEmission", "PendingRootAlphaDivs")
    act = {"E-1": [pend[nm]["E-1"] - pend[nm]["E-2"] for nm in names], "E+1": [pend[nm]["E+1"] for nm in names]}
    emitting = any(act["E+1"]) or any(act["E-1"])
    check = {}
    for lab, prev in (("E-1", "E-2"), ("E+1", "E")):
        s = block_split(lab, prev)
        if s is not None and emitting:
            s = list(s)
            if act[lab][2] == 0: s[2] = 0  # root sell off this block: root's share was recycled, not accrued
            check[lab] = {"model": s, "chain": act[lab], "equal": s == act[lab]}
    sE = block_split("E", "E-1") if emitting else (0, 0, 0)
    if sE is None:
        return {"local": None, "why": "no SubnetEmissionWeights at E"}
    sE = list(sE)
    root_sell = act["E+1"][2] > 0 or act["E-1"][2] > 0
    if not root_sell: sE[2] = 0
    out = {"miner": pend[names[0]]["E-1"] + sE[0], "local": pend[names[1]]["E-1"] + sE[1], "root": pend[names[2]]["E-1"] + sE[2],
           "increment_E": sE, "emitting": emitting, "root_sell": root_sell, "model_check": check,
           "model_check_equal": all(c["equal"] for c in check.values()) if check else None}
    b = d.get("budgets") or {}
    out["delta_vs_dumped"] = {k: out[k] - b[k] for k in ("miner", "local", "root") if k in b}
    return out


# With several mechanisms the netuid-level u16 vectors are emission-weighted averages over mechanisms, and each
# mechanism's weight is its share of the total budget, so a rao of budget can move them by one u16 unit as well.
BUDGET_SENSITIVE_MULTI = {"Emission", "Dividends", "Consensus", "StakeWeight", "ValidatorTrust"}


def run_pinned(d: dict, tag: str | None = None, overrides: list[str] | None = None, max_delta: int = 3, **kw) -> dict:
    """run(), and if the stored Emission vector differs, retry with the dividend budget moved by +-1..max_delta rao.

    Why: the miner budget is pinned exactly (Pending(E-1) + one block's increment, and it equals the chain's miner event
    sum), but the per-block validator and root increments are floored separately, so their sum at block E can differ by a
    rao or two from the neighbouring blocks' increments, and the chain stores no record of it. Emission (= combined
    emission x total budget) reveals the total. On a multi-mechanism subnet the same rao also moves the netuid-level
    aggregates (BUDGET_SENSITIVE_MULTI). Retries only when payouts and Bonds already match. Returns the run with o["budget_delta_rao"] (0 = budgets as dumped) and
    o["first_compare"] (the comparison with unadjusted budgets)."""
    o = run(d, tag, overrides, **kw)
    c0 = compare(d, o)
    o["budget_delta_rao"], o["first_compare"] = 0, c0
    multi = int(d.get("flags", {}).get("mech_count") or 1) > 1
    sensitive = BUDGET_SENSITIVE_MULTI if multi else {"Emission"}
    if c0["byte_exact"] or not (c0["payouts_equal"] and c0["bonds_equal"]) or \
            any(not v["bytes_equal"] for k, v in c0["vectors"].items() if k not in sensitive):
        return o
    b = d["budgets"]
    for delta in [x for k in range(1, max_delta + 1) for x in (-k, k)]:
        ov = list(overrides or []) + [f"budgets {b['miner']} {max(0, b['local'] + delta)} {b['root']}"]
        o2 = run(d, tag, ov, **kw)
        if compare(d, o2)["byte_exact"]:
            o2["budget_delta_rao"], o2["first_compare"] = delta, c0
            return o2
    return o


# --------------------------------------------------------------------------------------------------- compare
def compare(d: dict, o: dict) -> dict:
    """Replay vs what the chain stored at E: every output vector byte for byte, Bonds rows, and each miner payout
    (per mechanism) against the IncentiveAlphaEmittedToMiners event to the rao."""
    res = {"vectors": {}, "maps": {}, "events": {}}
    for nm, ch in d["chain_at_E"].items():
        mine = o["out"].get(nm)
        w = WIDTH[nm.split("[")[0]]
        a, b = vec(ch, w), vec(mine or "", w) if mine is not None else None
        r = {"bytes_equal": (ch or "") == (mine or ""), "n_chain": len(a or []), "n_replay": len(b or [])}
        if not r["bytes_equal"] and a is not None and b is not None:
            diffs = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
            r.update(entries_differ=len(diffs) + abs(len(a) - len(b)), first_uids=diffs[:10],
                     max_abs_off=max([abs(a[i] - b[i]) for i in diffs] or [0]))
        res["vectors"][nm] = r
    for nm, ch in d["chain_maps_at_E"].items():
        mine = o["outp"].get(nm, {})
        ks = set(ch) | set(mine)
        bad = sorted(k for k in ks if ch.get(k) != mine.get(k))
        res["maps"][nm] = {"rows_chain": len(ch), "rows_replay": len(mine), "rows_differ": len(bad),
                           "first_differ_uids": [int.from_bytes(bytes.fromhex(k[-4:]), "little") for k in bad[:10]]}
    for idx, ch in d["chain_miner_events"].items():
        mine = o["events"].get(idx)
        if mine is None:
            res["events"][idx] = {"present": False}; continue
        diffs = [i for i in range(max(len(ch), len(mine))) if (ch[i] if i < len(ch) else None) != (mine[i] if i < len(mine) else None)]
        res["events"][idx] = {"present": True, "uids": len(ch), "uids_equal": len(ch) - len(diffs), "sum_chain": sum(ch),
                              "sum_replay": sum(mine), "first_differ": [(i, ch[i] if i < len(ch) else None, mine[i] if i < len(mine) else None) for i in diffs[:5]]}
    for idx in o["events"]:
        if idx not in d["chain_miner_events"]: res["events"][idx] = {"present": False, "note": "replay emitted, chain did not"}
    res["vectors_equal"] = sum(1 for r in res["vectors"].values() if r["bytes_equal"])
    res["vectors_total"] = len(res["vectors"])
    res["bonds_equal"] = all(m["rows_differ"] == 0 for m in res["maps"].values())
    res["payouts_equal"] = bool(res["events"]) and all(e.get("present") and e["uids_equal"] == e["uids"] for e in res["events"].values())
    res["byte_exact"] = res["vectors_equal"] == res["vectors_total"] and res["bonds_equal"] and res["payouts_equal"]
    return res


# ----------------------------------------------------------------------------------------------------- trace
_LOG = re.compile(r"^\s*(?:[\w]+: )?(\S+\.rs):(\d+): (.*)$")


def trace_records(text: str) -> list[tuple[str, int, str]]:
    recs, cur = [], None
    for line in text.splitlines():
        m = _LOG.match(line)
        if m: cur = [m.group(1), int(m.group(2)), m.group(3)]; recs.append(cur)
        elif cur: cur[2] += " " + line.strip()
    return [tuple(r) for r in recs]


def _pyval(v: str):
    s = re.sub(r"\b[A-Za-z]\w*\((-?[\d.e+-]+)\)", r"\1", v).replace("(", "[").replace(")", "]")
    s = re.sub(r"\btrue\b", "true", s)
    try: return json.loads(s)
    except Exception: return None


def uid_trace(text: str, uid: int, n: int, file_filter: str = "epoch") -> list[dict]:
    """Every value the epoch logged for `uid`, in execution order, with source file and line."""
    rows = []
    for f, ln, msg in trace_records(text):
        if file_filter and file_filter not in f: continue
        name, _, val = msg.partition(": ")
        if not _: continue
        if not val.startswith("["):
            rows.append({"file": f, "line": ln, "name": name, "value": val[:200], "scope": "scalar"}); continue
        x = _pyval(val)
        if not isinstance(x, list) or len(x) != n: continue
        if all(not isinstance(e, list) for e in x):
            rows.append({"file": f, "line": ln, "name": name, "value": x[uid], "scope": "vector"})
        elif all(isinstance(e, list) for e in x):
            if any(r and isinstance(r[0], list) for r in x):
                col = {i: e[1] for i, r in enumerate(x) for e in r if isinstance(e, list) and len(e) == 2 and e[0] == uid}
                row = {e[0]: e[1] for e in x[uid] if isinstance(e, list) and len(e) == 2}
            else:
                col = {i: r[uid] for i, r in enumerate(x) if len(r) > uid and r[uid]}
                row = {j: v for j, v in enumerate(x[uid]) if v}
            rows.append({"file": f, "line": ln, "name": name, "column": col, "row": row, "scope": "matrix"})
    return rows


# ------------------------------------------------------------------------------------------------------- CLI
def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="python -m yumareplay.native")
    sp = ap.add_subparsers(dest="cmd", required=True)
    a = sp.add_parser("dump"); a.add_argument("netuid", type=int); a.add_argument("--block", type=int); a.add_argument("--url", default=ARCHIVE); a.add_argument("-o", required=True)
    b = sp.add_parser("replay"); b.add_argument("dump"); b.add_argument("--tag"); b.add_argument("--bin"); b.add_argument("--overrides"); b.add_argument("--trace-uid", type=int); b.add_argument("--workdir")
    x = ap.parse_args(argv)
    if x.cmd == "dump":
        d = dump(x.netuid, x.block, x.url); save(d, x.o)
        print(json.dumps({"netuid": d["netuid"], "epoch_block": d["epoch_block"], "spec": d["spec_E-1"], "flags": d["flags"],
                          "kv": len(d["kv"]), "rpc_calls": d["rpc_calls"], "dump_seconds": d["dump_seconds"]}))
    else:
        d = load(x.dump)
        ov = Path(x.overrides).read_text().splitlines() if x.overrides else None
        o = run(d, x.tag, ov, trace=x.trace_uid is not None, binary=x.bin, workdir=x.workdir)
        out = {"tag": o["tag"], "epoch_ms": o["epoch_ms"], "wall_ms": o["wall_ms"], "compare": compare(d, o)}
        if x.trace_uid is not None:
            out["trace"] = uid_trace(Path(o["trace_path"]).read_text(), x.trace_uid, d["flags"]["n"])
        print(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    main()
