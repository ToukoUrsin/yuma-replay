"""Commit-reveal column mask, read straight from a native dump.

On a commit-reveal subnet, subtensor's epoch (run_epoch.rs, "Commit-reveal column mask") drops every weight a validator
gives to a UID registered after that validator's earliest pending weight commit: `commit_block < block_at_registration`.
A miner that registers while the big validators have commits in flight earns nothing from them until those commits
are revealed and no older one is pending. This module finds those (validator, miner) pairs in a dump; the native
runner's trace confirms them (the weight survives the outdate mask and is gone after the mask).
"""
from __future__ import annotations

from . import native as N


def _u64(b: bytes, i: int) -> int:
    return int.from_bytes(b[i:i + 8], "little")


def _scalar(d, name, params, dflt=None):
    if name not in d["items"]:
        return dflt
    v = d["kv"].get(N.storage_key(d, name, params))
    return int.from_bytes(bytes.fromhex(v), "little") if v else dflt


def current_epoch(d: dict) -> int:
    """subtensor's current_epoch_with_lookahead at the epoch block: SubnetEpochIndex + 1 (the epoch fires this block);
    older runtimes without the counter: (block + netuid + 1) // (tempo + 1)."""
    n, E = d["netuid"], d["epoch_block"]
    idx = _scalar(d, "SubnetEpochIndex", [n])
    if idx is not None:
        return idx + 1
    tempo = d["flags"].get("tempo") or 360
    return (E + n + 1) // (tempo + 1)


def pending_commit_blocks(d: dict) -> dict[int, int]:
    """uid -> earliest commit_block among its unexpired pending commits (TimelockedWeightCommits v4 and WeightCommits v2),
    as the epoch of this dump sees them (expired: current epoch > commit epoch + reveal period, as is_commit_expired)."""
    hk_uid = {h: u for u, h in enumerate(d.get("hotkeys") or []) if h}
    kv, out = d["kv"], {}
    cur = current_epoch(d)
    period = _scalar(d, "RevealPeriodEpochs", [d["netuid"]], 1)
    live = lambda ce: not cur > ce + period
    for idx in d.get("mech_idx") or [d["netuid"]]:
        pre = N.storage_key(d, "TimelockedWeightCommits", [idx])[2:]
        for k, v in kv.items():
            if not (k.removeprefix("0x").startswith(pre) and v):
                continue
            if not live(int.from_bytes(bytes.fromhex(k.removeprefix("0x")[-16:]), "little")):  # key: Twox64Concat(epoch)
                continue
            b = bytes.fromhex(v)
            n, i = N.compact(b)
            for _ in range(n):
                who, cb = b[i:i + 32].hex(), _u64(b, i + 32)
                ln, i = N.compact(b, i + 40)
                i += ln + 8
                u = hk_uid.get(who)
                if u is not None:
                    out[u] = min(out.get(u, cb), cb)
        if "WeightCommits" in d["items"]:
            pre2 = N.storage_key(d, "WeightCommits", [idx])[2:]
            for k, v in kv.items():
                if not (k.removeprefix("0x").startswith(pre2) and v):
                    continue
                who = k.removeprefix("0x")[-64:]  # Twox64Concat(AccountId): the account is the key's last 32 bytes
                b = bytes.fromhex(v)
                n, i = N.compact(b)
                for _ in range(n):  # (H256 hash, commit_epoch u64, commit_block u64, reveal_block u64): earliest active
                    if live(_u64(b, i + 32)):
                        u = hk_uid.get(who)
                        if u is not None:
                            out[u] = min(out.get(u, _u64(b, i + 40)), _u64(b, i + 40))
                        break
                    i += 56
    return out


def _vec(d, name, params, width):
    v = d["kv"].get(N.storage_key(d, name, params)) or d["kv"].get(N.storage_key(d, name, params)[2:])
    return N.vec("0x" + v, width) if v else None


def masked_pairs(d: dict) -> list[dict]:
    """(validator, miner) weights the column mask removes: validator v has a nonzero Weights entry on miner u, set after u
    registered (so the outdate mask keeps it), and v's earliest pending commit is older than u's registration."""
    if not d["flags"].get("commit_reveal"):
        return []
    n, netuid = d["flags"]["n"], d["netuid"]
    cbs = pending_commit_blocks(d)
    reg = [int.from_bytes(bytes.fromhex(d["kv"].get(N.storage_key(d, "BlockAtRegistration", [netuid, u]), "00")), "little")
           for u in range(n)]
    idx = (d.get("mech_idx") or [netuid])[0]
    lu = _vec(d, "LastUpdate", [idx], 8) or [0] * n
    out = []
    for v, cb in sorted(cbs.items()):
        raw = d["kv"].get(N.storage_key(d, "Weights", [idx, v]))
        if not raw:
            continue
        row = N.pairs("0x" + raw)
        tot = sum(w for _, w in row) or 1
        for u, w in row:
            if w > 0 and u != v and u < n and cb < reg[u] and v < len(lu) and lu[v] > reg[u]:
                out.append({"validator": v, "uid": u, "commit_block": cb, "registered_at": reg[u], "last_update": lu[v],
                            "w_u16": w, "w_share": w / tot})
    return out
