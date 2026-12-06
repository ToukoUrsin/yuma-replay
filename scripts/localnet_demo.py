#!/usr/bin/env python
"""End-to-end demo on a local subtensor chain: yumareplay's set_weights guard blocks a bad row, then sends a good one.

    docker run -d --name yr-localnet -p 127.0.0.1:19944:9944 ghcr.io/opentensor/subtensor-localnet:devnet-ready
    uv run --extra web python scripts/localnet_demo.py --ws ws://127.0.0.1:19944

Local chain only (refuses anything but ws://127.0.0.1 / localhost unless --i-know). Uses //Alice (funded, sudo on
localnet) to fund a fresh wallet made in a temp dir, registers a subnet, sets tempo / commit-reveal / rate limits
with sudo, registers 2 validators and 3 miners, stakes, lets both validators agree on miners A and B, then:
  1. yumareplay preflight with a row that puts everything on miner C  -> FAIL, exit 1
  2. set_weights_checked(bad row)  -> PreflightBlocked, nothing changes on chain
  3. set_weights_checked(good row) -> sent and included; weights read back; ValidatorTrust after the epoch vs predicted
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
from datetime import datetime, timezone

import bittensor as bt
from bittensor._generated import storage as S
from bittensor.sp_core import Keypair

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from yumareplay.preflight import PreflightBlocked, quantise, set_weights_checked  # noqa: E402

# --- compat shim (localnet only) -------------------------------------------------------------------------------
# bittensor SDK 11.3.8 and yumareplay read a few storage items that runtimes newer than this localnet image added
# (e.g. SubtensorModule.SubnetEpochConsensus, ConsensusByMechanism). On the older runtime those reads raise
# StorageFunctionNotFound. Here such a read returns what the older runtime means instead: the per-subnet item it
# replaced when there is one (ConsensusByMechanism -> Consensus), else None (the item's "not set" value: e.g. no
# SubnetEpochConsensus = plain Yuma). Nothing else in the SDK or in yumareplay is changed; signing and submission
# are the SDK's own.
SHIM_LOG = []


def install_compat_shim():
    from bittensor._substrate import RpcSubstrate
    from bittensor._transport.errors import StorageFunctionNotFound
    renamed = {("SubtensorModule", "ConsensusByMechanism"): ("SubtensorModule", "Consensus")}
    orig = RpcSubstrate.query

    async def query(self, module, storage_function, params=None, block_hash=None):
        try:
            return await orig(self, module, storage_function, params, block_hash)
        except StorageFunctionNotFound:
            alt = renamed.get((module, storage_function))
            key = f"{module}.{storage_function}" + (f" -> {alt[0]}.{alt[1]}" if alt else " -> None")
            if key not in SHIM_LOG:
                SHIM_LOG.append(key)
            if alt:
                return await orig(self, alt[0], alt[1], params, block_hash)
            return None

    RpcSubstrate.query = query


A = bt.calls.AdminUtils
U16 = 65535


def log(*a):
    print(*a, flush=True)


def plain(v):
    v = getattr(v, "value", v)
    if isinstance(v, dict) and len(v) == 1:
        k, val = next(iter(v.items()))
        return k if val in (None, ()) else plain(val)
    if isinstance(v, (list, tuple)):
        return [plain(a) for a in v]
    return v


def ok(res, what):
    if not res.success:
        raise SystemExit(f"{what} failed: {res.message} {res.error}")
    for e in res.events:
        if e.get("module_id") == "Sudo" and e.get("event_id") == "Sudid":
            r = e.get("attributes", {}).get("sudo_result")
            if isinstance(r, dict) and "Err" in r:
                raise SystemExit(f"{what}: sudo call failed inside: {r}")
    return res


def event(res, module, name):
    for e in res.events:
        if e.get("module_id") == module and e.get("event_id") == name:
            return e.get("attributes")
    return None


def ext_hash(st, res):
    """Hash of the extrinsic named by res.extrinsic_id ("block-index"), read back from the block."""
    if not res.extrinsic_id:
        return None
    blk, idx = res.extrinsic_id.split("-")
    bi = st.block_info(int(blk))
    return bi.extrinsics[int(idx)].get("extrinsic_hash"), bi.number, bi.hash


def weights_of(st, netuid, uid):
    """The row as stored on chain: {uid: u16} plus that hotkey's LastUpdate."""
    raw = st.query(S.SubtensorModule.Weights, [netuid, uid]) or []
    row = {int(plain(j)): int(plain(w)) for j, w in raw}
    lu = [int(plain(a)) for a in (st.query(S.SubtensorModule.LastUpdate, [netuid]) or [])]
    return row, (lu[uid] if uid < len(lu) else None)


def vtrust(st, netuid):
    return [int(plain(a)) / U16 for a in (st.query(S.SubtensorModule.ValidatorTrust, [netuid]) or [])]


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--as-cli":   # the yumareplay CLI, with the compat shim installed
        install_compat_shim()
        from yumareplay.cli import main as cli_main
        sys.exit(cli_main(sys.argv[2:]))
    install_compat_shim()
    ap = argparse.ArgumentParser()
    ap.add_argument("--ws", default="ws://127.0.0.1:19944")
    ap.add_argument("--image", default="ghcr.io/opentensor/subtensor-localnet:devnet-ready", help="label for the header")
    ap.add_argument("--tempo", type=int, default=100)
    ap.add_argument("--i-know", action="store_true", help="allow a non-local endpoint (do not)")
    a = ap.parse_args()
    WS = a.ws
    if not a.i_know and not any(h in WS for h in ("127.0.0.1", "localhost")):
        raise SystemExit("refusing a non-local endpoint; this demo is for a localnet")

    for i in range(120):   # a fresh container needs a few seconds before its RPC answers
        try:
            st = bt.Subtensor(WS)
            if st.block > 2:
                break
        except Exception:
            pass
        time.sleep(1)
    else:
        raise SystemExit(f"no chain at {WS}")
    log(f"# yumareplay set_weights guard on a local subtensor chain")
    log(f"# date: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}")
    log(f"# image: {a.image}")
    log(f"# endpoint: {WS}  spec_version {st.spec_version}  head #{st.block}  bittensor SDK {bt.__version__}")
    log("# compat shim on: storage items newer than this runtime read as their older equivalent or None (see top of script)")
    log()

    alice_kp = Keypair.from_uri("//Alice")
    alice = types.SimpleNamespace(coldkey=alice_kp, coldkeypub=alice_kp, hotkey=alice_kp)

    # --- wallet in a temp dir (never ~/.bittensor) ---
    tmp = tempfile.mkdtemp(prefix="yr-localnet-wallet-")
    names = ["owner", "val1", "val2", "minerA", "minerB", "minerC"]
    W = {}
    for i, n in enumerate(names):
        w = bt.Wallet("yrdemo", n, path=tmp)
        if i == 0:
            w.create_new_coldkey(use_password=False, suppress=True)
        w.create_new_hotkey(use_password=False, suppress=True)
        W[n] = w
    cold = W["owner"]
    log(f"== wallet (temp dir {tmp})")
    log(f"coldkey {cold.coldkeypub.ss58_address}")
    for n in names:
        log(f"  hotkey {n:7s} {W[n].hotkey.ss58_address}")

    log("== fund the coldkey from //Alice")
    r = ok(st.execute(bt.Transfer(dest_ss58=cold.coldkeypub.ss58_address, amount_tao=bt.tao(20000), keep_alive=True), alice), "transfer")
    log(f"transfer 20000 TAO: block {r.block_hash} ext {r.extrinsic_id}; balance {st.balances.balance(coldkey_ss58=cold.coldkeypub.ss58_address)}")

    def sudo(call, what):
        r = ok(st.submit_call(bt.calls.Sudo.sudo(call=st.compose(call)), alice), what)
        log(f"sudo {what}: ok (ext {r.extrinsic_id})")

    sudo(A.sudo_set_network_rate_limit(0), "network_rate_limit=0")
    sudo(A.sudo_set_admin_freeze_window(0), "admin_freeze_window=0")
    sudo(A.sudo_set_start_call_delay(0), "start_call_delay=0")

    log("== register a subnet")
    r = ok(st.execute(bt.RegisterSubnet(hotkey_ss58=W["owner"].hotkey.ss58_address), cold), "register subnet")
    added = event(r, "SubtensorModule", "NetworkAdded")
    netuid = int(plain(list(added.values())[0]) if isinstance(added, dict) else plain(added[0]))
    log(f"subnet {netuid} registered: ext {r.extrinsic_id}")

    sudo(A.sudo_set_tempo(netuid, a.tempo), f"tempo={a.tempo}")
    sudo(A.sudo_set_commit_reveal_weights_enabled(netuid, False), "commit_reveal_weights_enabled=false")
    sudo(A.sudo_set_weights_set_rate_limit(netuid, 0), "weights_set_rate_limit=0")
    sudo(A.sudo_set_min_allowed_weights(netuid, 1), "min_allowed_weights=1")
    sudo(A.sudo_set_max_registrations_per_block(netuid, 16), "max_registrations_per_block=16")
    sudo(A.sudo_set_target_registrations_per_interval(netuid, 16), "target_registrations_per_interval=16")
    r = st.execute(bt.StartCall(netuid=netuid), cold)
    log(f"start_call: {'ok' if r.success else r.message} (ext {r.extrinsic_id})")

    log("== register 2 validator hotkeys and 3 miner hotkeys")
    for n in names[1:]:
        # raw call: the SDK's BurnedRegister intent reads storage (CollateralLockShare) this older localnet runtime lacks
        r = ok(st.submit_call(bt.calls.SubtensorModule.burned_register(netuid=netuid, hotkey=W[n].hotkey.ss58_address), cold),
               f"register {n}")
        log(f"burned_register {n}: ext {r.extrinsic_id}")
    m = st.subnets.metagraph(netuid=netuid)
    uid = {str(x.hotkey): int(x.uid) for x in m.neurons}
    U = {n: uid[W[n].hotkey.ss58_address] for n in names}
    log("uids: " + ", ".join(f"{n}={U[n]}" for n in names))

    log("== stake: val2 3000 TAO, then val1 1000 TAO (val1 alone stays under kappa, so it cannot move consensus by itself)")
    for n, amt in (("val2", 3000), ("val1", 1000)):
        r = ok(st.execute(bt.AddStake(hotkey_ss58=W[n].hotkey.ss58_address, netuid=netuid, amount_tao=bt.tao(amt),
                                      slippage_protection=False), cold), f"stake {n}")
        log(f"add_stake {n}: ext {r.extrinsic_id}")

    log("== wait for an epoch (validator permits)")
    ev = st.wait_for_epoch(netuid, timeout=600)
    m = st.subnets.metagraph(netuid=netuid)
    for x in m.neurons:
        log(f"  uid {x.uid} permit={bool(x.validator_permit)} stake={x.total_stake}")

    mA, mB, mC = U["minerA"], U["minerB"], U["minerC"]
    v1, v2 = U["val1"], U["val2"]
    log("== both validators score miners A and B (plain bt.set_weights, no guard)")
    for n, row in (("val1", {mA: 0.6, mB: 0.4}), ("val2", {mA: 0.5, mB: 0.5})):
        r = bt.set_weights(netuid, row, wallet=W[n], network=WS)
        log(f"set_weights {n} {row}: ext {r.extrinsic_id}")

    log("== wait for an epoch (validator trust stored)")
    ev = st.wait_for_epoch(netuid, timeout=600)
    vt = vtrust(st, netuid)
    log(f"epoch at block {ev.block}: ValidatorTrust val1={vt[v1]:.6f} val2={vt[v2]:.6f}")

    bad = {mC: 1.0}
    good = {mA: 0.55, mB: 0.45}
    bad_s = ",".join(f"{u}:{w}" for u, w in bad.items())
    good_s = ",".join(f"{u}:{w}" for u, w in good.items())

    # --- step 1: the CLI ---
    log()
    log("== STEP 1: yumareplay preflight with the bad row (everything on miner C, whom nobody else scores)")
    args = ["--network", WS, "preflight", str(netuid), str(v1), "--weights", bad_s, "--max-drop", "0.05"]
    cmd = [sys.executable, os.path.abspath(__file__), "--as-cli"] + args
    log("$ yumareplay " + " ".join(args))
    log("  (run as a subprocess: python scripts/localnet_demo.py --as-cli ..., i.e. yumareplay.cli.main with the compat shim)")
    p = subprocess.run(cmd, capture_output=True, text=True)
    log(p.stdout.rstrip())
    if p.stderr.strip():
        log(p.stderr.rstrip())
    log(f"(exit {p.returncode})")

    # --- step 2: the guard refuses ---
    log()
    log("== STEP 2: set_weights_checked with the bad row")
    before = weights_of(st, netuid, v1)
    log(f"on chain before: Weights[{netuid}][{v1}] = {before[0]}  LastUpdate = {before[1]}")
    log(f">>> set_weights_checked({netuid}, {bad}, wallet=Wallet('yrdemo','val1'), network={WS!r}, max_drop=0.05)")
    try:
        set_weights_checked(netuid, bad, wallet=W["val1"], network=WS, max_drop=0.05)
        log("NOT BLOCKED (unexpected)")
    except PreflightBlocked as e:
        rp = e.report
        log(f"PreflightBlocked: {e}")
        log(f"  report: vtrust_before={rp['vtrust_before']} vtrust_after={rp['vtrust_after']} clipped_share={rp['clipped_share']} "
            f"epoch_block={rp['epoch_block']} blocks_left={rp['blocks_left']}")
    st.wait_for_block(st.block + 3)
    after = weights_of(st, netuid, v1)
    log(f"on chain after:  Weights[{netuid}][{v1}] = {after[0]}  LastUpdate = {after[1]}  (head #{st.block})")
    log(f"unchanged: {before == after}")

    # --- step 3: the guard passes and sends ---
    log()
    log("== STEP 3: set_weights_checked with the good row")
    ev = st.wait_for_epoch(netuid, timeout=600)   # start right after an epoch, so the row lands well before the next one
    log(f"(epoch ran at block {ev.block}; head #{st.block})")
    log(f">>> set_weights_checked({netuid}, {good}, wallet=Wallet('yrdemo','val1'), network={WS!r}, max_drop=0.05)")
    rep, res = set_weights_checked(netuid, good, wallet=W["val1"], network=WS, max_drop=0.05)
    log(f"pre-flight: pass={rep['pass']} vtrust_before={rep['vtrust_before']} vtrust_after={rep['vtrust_after']} "
        f"forecast={rep['forecast']} ({rep['forecast_basis']}) clipped_share={rep['clipped_share']} "
        f"epoch_block={rep['epoch_block']} blocks_left={rep['blocks_left']}")
    log(f"ExtrinsicResult: {json.dumps(res.to_dict(), default=str)}")
    h = ext_hash(st, res)
    if h:
        log(f"extrinsic hash {h[0]}  in block #{h[1]} {h[2]}")
    got, lu = weights_of(st, netuid, v1)
    want = {u: int(w) for u, w in quantise(good).items()}
    log(f"on chain now: Weights[{netuid}][{v1}] = {got}  LastUpdate = {lu}")
    log(f"expected (good row max-upscaled to u16): {want}  match: {got == want}")
    ev = st.wait_for_epoch(netuid, timeout=600)
    vt = vtrust(st, netuid)
    log(f"next epoch ran at block {ev.block} (pre-flight said {rep['epoch_block']})")
    log(f"ValidatorTrust val1 stored: {vt[v1]:.6f}   pre-flight predicted: {rep['vtrust_after']:.6f}   "
        f"diff {vt[v1] - rep['vtrust_after']:+.6f}")
    log(f"(val2 stored {vt[v2]:.6f})")
    log(f"compat shim reads in this process: {SHIM_LOG}")
    shutil.rmtree(tmp, ignore_errors=True)
    log(f"done; temp wallet {tmp} removed")


if __name__ == "__main__":
    main()
