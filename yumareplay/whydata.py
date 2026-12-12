"""Archive reads for `yuma why`, cached on disk so a second run of the same question needs no network.

Every read is pinned to a block, so a cached value never goes stale. The cache directory holds:
  reads.sqlite             storage values, storage maps, filtered events, runtime spec per block
  epochs/<netuid>_<E>.json.gz   python-engine epoch inputs (EpochInputs, as scripts/baseline and s1 save them)
  native/<netuid>_<E>.json.gz   raw-storage dumps for the native (subtensor Rust) engine (yumareplay.native.dump)
  runs/<sha>.json          native runner results per (dump, runtime tag, overrides)
Set YUMA_WHY_CACHE to move it (default ~/.cache/yuma-why) and YUMA_WHY_OFFLINE=1 to forbid network reads (tests);
YUMA_WHY_NO_MEMO=1 re-runs every native replay instead of reading the memo (runs/).
"""
from __future__ import annotations

import dataclasses
import gzip
import hashlib
import json
import os
import sqlite3
import sys
import time
import zlib
from pathlib import Path

from .yuma import U16, EpochInputs

ARCHIVE = "archive"
PACE = 0.05
# The drop search of a validator reads its stored Dividends at every epoch of the window (about 500 reads for 7 days on a
# 100-block tempo); the pay index holds Incentive only. Those reads go out over this many archive connections at once
# (0.13 s a read on one connection, about 0.02 s with 4: measured 12 Dec 2026). 1 turns it off.
PAR_READS = int(os.environ.get("YUMA_PAR_READS") or 4)


class CacheMiss(RuntimeError):
    """Offline mode and the value is not in the cache."""


def cache_dir() -> Path:
    return Path(os.environ.get("YUMA_WHY_CACHE") or Path.home() / ".cache" / "yuma-why")


def _log(**kw):
    if os.environ.get("YUMA_WHY_QUIET"):
        return
    print(json.dumps(kw, default=str), file=sys.stderr, flush=True)


class Archive:
    """Block-pinned chain reads through the bittensor SDK, with a disk cache and archive-friendly retries."""

    def __init__(self, network: str | None = None, root: str | Path | None = None, offline: bool | None = None,
                 index_url: str | None = None):
        self.network = network or os.environ.get("YR_NETWORK") or ARCHIVE
        # the hosted pay index (GET {index_url}/api/series/N/U): stored Incentive at every epoch, read in one request; the
        # drop it points to is checked against the archive before it is used (pay_points / Why.bisect)
        self.index_url = None if (offline if offline is not None else os.environ.get("YUMA_WHY_OFFLINE") == "1") else index_url
        self._hosted: dict = {}
        self.root = Path(root) if root else cache_dir()
        for sub in ("epochs", "native", "runs"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        self.offline = bool(int(os.environ.get("YUMA_WHY_OFFLINE", "0"))) if offline is None else offline
        self.db = sqlite3.connect(str(self.root / "reads.sqlite"))
        self.db.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v BLOB)")
        self._st = None
        self._par: list = []   # extra archive connections for parallel reads (prefetch_storage), kept between questions
        self.stats = {"live": 0, "cached": 0, "refusals": 0, "retries": 0}

    # ----------------------------------------------------------------------------------------------- plumbing
    @property
    def st(self):
        if self.offline:
            raise CacheMiss("offline: a network read was needed")
        if self._st is None:
            import bittensor as bt
            self._st = bt.Subtensor(self.network)
        return self._st

    def _get(self, k: str):
        r = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        if r is None:
            return False, None
        self.stats["cached"] += 1
        return True, json.loads(zlib.decompress(r[0]))

    def _put(self, k: str, v):
        self.db.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (k, zlib.compress(json.dumps(v, default=str).encode(), 6)))
        self.db.commit()

    def call(self, fn, label: str = ""):
        """Run one live read: paced, waits out the archive's 'Historical work rate limit exceeded', retries timeouts."""
        if self.offline:
            raise CacheMiss(f"offline: {label}")
        policy_waits, other_waits = [30, 60, 120, 240, 300, 300], [2, 5, 15, 30, 60]
        pi = oi = 0
        while True:
            self.stats["live"] += 1
            time.sleep(PACE)
            try:
                return fn()
            except Exception as e:  # noqa: BLE001 - the SDK raises many kinds; all are retried or re-raised
                msg = repr(e)
                if "rate limit" in msg.lower() or type(e).__name__ == "RpcPolicyError":
                    self.stats["refusals"] += 1
                    if pi >= len(policy_waits):
                        raise
                    _log(archive_refusal=label, wait_s=policy_waits[pi]); time.sleep(policy_waits[pi]); pi += 1
                else:
                    self.stats["retries"] += 1
                    if oi >= len(other_waits):
                        raise
                    _log(retry=label, wait_s=other_waits[oi], err=msg[:160]); time.sleep(other_waits[oi]); oi += 1
                    self._st = None if "closed" in msg.lower() or "connection" in msg.lower() else self._st

    def cached(self, k: str, fn):
        hit, v = self._get(k)
        if hit:
            return v
        v = self.call(fn, k)
        self._put(k, v)
        return v

    # ----------------------------------------------------------------------------------------------- reads
    def head(self) -> int:
        """Finalized head (never cached)."""
        return int(self.call(lambda: self.st.finalized_block, "head"))

    def storage(self, item: str, params: list, block: int):
        from bittensor._generated import storage as S
        from .chain import _plain
        it = getattr(S.SubtensorModule, item)
        return self.cached(f"s|{item}|{json.dumps(params)}|{block}", lambda: _plain(self.st.at(block).query(it, params)))

    def storage_map(self, item: str, params: list, block: int) -> list:
        from bittensor._generated import storage as S
        from .chain import _plain
        it = getattr(S.SubtensorModule, item)
        return self.cached(f"m|{item}|{json.dumps(params)}|{block}",
                           lambda: [[_plain(k), _plain(v)] for k, v in self.st.at(block).query_map(it, params)])

    def prefetch_storage(self, item: str, params: list, blocks: list[int]) -> int:
        """Read one storage item at many blocks over PAR_READS archive connections at once into the cache, so the
        sequential reads that follow (storage()) are cache hits. Best effort: a block a connection could not read is
        left to storage(), which retries with the full archive policy. Returns the number of blocks read here."""
        if self.offline or PAR_READS <= 1:
            return 0
        key = lambda b: f"s|{item}|{json.dumps(params)}|{b}"
        todo = [b for b in dict.fromkeys(blocks) if self.db.execute("SELECT 1 FROM kv WHERE k=?", (key(b),)).fetchone() is None]
        if len(todo) < 2 * PAR_READS:
            return 0
        import bittensor as bt
        from concurrent.futures import ThreadPoolExecutor
        from bittensor._generated import storage as S
        from .chain import _plain
        it = getattr(S.SubtensorModule, item)
        k = PAR_READS
        while len(self._par) < k:
            self._par.append(None)

        def work(i):
            out = []
            for b in todo[i::k]:
                for wait in (2, 10, 30, None):
                    try:
                        if self._par[i] is None:
                            self._par[i] = bt.Subtensor(self.network)
                        out.append((b, _plain(self._par[i].at(b).query(it, params))))
                        break
                    except Exception as e:  # noqa: BLE001 - refusals and dropped sockets: wait, reconnect, then leave it
                        msg = repr(e).lower()
                        if "closed" in msg or "connection" in msg:
                            self._par[i] = None
                        if wait is None:
                            return out
                        time.sleep(wait)
            return out
        with ThreadPoolExecutor(k) as ex:
            got = [x for part in ex.map(work, range(k)) for x in part]
        for b, v in got:   # the cache is this thread's sqlite connection: written here, in one commit
            self.db.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (key(b), zlib.compress(json.dumps(v, default=str).encode(), 6)))
        self.db.commit()
        self.stats["live"] += len(got)
        self.stats["cached"] -= len(got)   # storage() counts each again as a cache hit
        return len(got)

    def vec(self, item: str, params: list, block: int) -> list[int]:
        from .chain import _vec
        return _vec(self.storage(item, params, block))

    def events(self, block: int) -> list[dict]:
        """SubtensorModule / AdminUtils / Sudo / System code events at a block, attributes as strings."""
        from bittensor._generated import storage as S

        def read():
            out = []
            for e in self.st.at(block).query(S.System.Events, []) or []:
                mod, eid = e.get("module_id"), e.get("event_id")
                if mod in ("SubtensorModule", "AdminUtils", "Sudo") or (mod == "System" and eid == "CodeUpdated"):
                    if eid in ("IncentiveAlphaEmittedToMiners", "AutoStakeAdded", "TransactionFeePaidWithAlpha"):
                        continue
                    out.append({"phase": str(e.get("phase")), "xt": e.get("extrinsic_idx"), "module": mod, "event": eid,
                                "attrs": str(e.get("attributes"))[:400]})
            return out
        return self.cached(f"ev|{block}", read)

    def spec(self, block: int) -> int:
        """Runtime spec_version that was live in the state of `block` (it executes block+1)."""
        return int(self.cached(f"spec|{block}", lambda: int(self.st.at(block).spec_version)))

    def last_epoch(self, netuid: int, block: int) -> int:
        h = self._hosted_at(netuid, None, block)
        if h is not None:
            return h[0]
        return int(self.storage("LastMechansimStepBlock", [netuid], block) or 0)

    def incentive(self, netuid: int, block: int) -> list[int]:
        return self.vec("Incentive", [netuid], block)

    # ------------------------------------------------------------------------------------- the drop search
    def hosted_series(self, netuid: int, uid: int) -> dict | None:
        """The hosted pay index's series for one UID ({blocks, u16, seen_until, tempo}), fetched once; None without one."""
        if not self.index_url:
            return None
        k = (netuid, uid)
        if k not in self._hosted:
            import urllib.request
            url = f"{self.index_url.rstrip('/')}/api/series/{netuid}/{uid}"
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "yuma-why"}), timeout=20) as r:
                    s = json.load(r)
                self._hosted[k] = s if s.get("blocks") else None
            except Exception as e:  # noqa: BLE001 - no index: every epoch is read from the archive instead
                _log(index=url, error=repr(e)[:160])
                self._hosted[k] = None
        return self._hosted[k]

    def _hosted_at(self, netuid: int, uid: int | None, block: int):
        """(epoch block, stored u16 of uid) from the hosted series when it covers `block`, else None."""
        ss = [self._hosted.get((netuid, uid))] if uid is not None else [s for (n, _), s in self._hosted.items() if n == netuid]
        for s in ss:
            if s:
                i = series_pos(s["blocks"], s.get("seen_until"), s.get("tempo"), block)
                if i is not None:
                    return int(s["blocks"][i]), (int(s["u16"][i]) if uid is not None else None)
        return None

    def pay_value(self, netuid: int, uid: int, block: int, which: str = "Incentive", chain: bool = False) -> tuple[int, str]:
        """(stored u16 of uid at block, where it was read: "index" or "archive"). chain=True skips every index."""
        if which == "Incentive" and not chain:
            h = self._hosted_at(netuid, uid, block)
            if h is not None:
                self.stats["index"] = self.stats.get("index", 0) + 1
                return h[1], "index"
            n0 = self.stats.get("index", 0)
            v = self.incentive(netuid, block)
            return (int(v[uid]) if uid < len(v) else 0), ("index" if self.stats.get("index", 0) > n0 else "archive")
        if which == "Incentive":  # chain=True: the archive's stored value (only the CLI, whose Archive has no in-process index)
            v = self.incentive(netuid, block)
            return (int(v[uid]) if uid < len(v) else 0), "archive"
        v = self.vec(which, [netuid], block)
        return (int(v[uid]) if uid < len(v) else 0), "archive"

    def pay_points(self, netuid: int, uid: int, frm: int, to: int, which: str = "Incentive", baseline: bool = True) -> list[list]:
        """[[block, u16, source]] ascending: the UID's stored value at every epoch block of (frm, to] (one read per epoch,
        stepping back from the last epoch by the tempo: epochs run every tempo blocks), plus the value at frm itself (the
        epoch in force when the window opens) when baseline is set. Answered by the pay index where it covers a block."""
        if which == "Incentive":
            self.hosted_series(netuid, uid)
        E = self.last_epoch(netuid, to)
        step = int(self.storage("Tempo", [netuid], to) or 0) or 360
        xs, X = [], E
        while X > frm:
            xs.append(X)
            X -= step
        if baseline:
            xs.append(frm)
        if which != "Incentive":  # not in any pay index: read every epoch over several connections at once first
            self.prefetch_storage(which, [netuid], xs)
        return [[x, *self.pay_value(netuid, uid, x, which)] for x in sorted(set(xs))]

    # ------------------------------------------------------------------------------------------- epoch inputs
    def lean_inputs(self, netuid: int, E: int) -> EpochInputs:
        """Python-engine inputs of epoch block E (s1's lean_epoch_inputs: 2 historical runtime calls), cached."""
        p = self.root / "epochs" / f"{netuid}_{E}.json.gz"
        if p.exists():
            self.stats["cached"] += 1
            with gzip.open(p, "rt") as f:
                return EpochInputs.from_dict(json.load(f))
        from .chain import _amount, activity_cutoff
        st = self.st
        before = st.at(E - 1)
        m0 = self.call(lambda: before.subnets.metagraph(netuid=netuid), f"metagraph {netuid}@{E - 1}")
        hp = self.call(lambda: before.subnets.subnet_hyperparameters(netuid=netuid), f"hparams {netuid}@{E - 1}") or {}
        weights = self.call(lambda: st.at(E).weights.weights(netuid=netuid), f"weights {netuid}@{E}")
        inc = self.incentive(netuid, E)
        owner_hk = str(self.storage("SubnetOwnerHotkey", [netuid], E - 1) or "")
        n = len(m0.neurons)
        owner_uid = next((int(x.uid) for x in m0.neurons if str(x.hotkey) == owner_hk), -1)
        kappa = hp.get("kappa", 32767)
        kappa = kappa / 65535 if kappa > 1 else float(kappa)
        x = EpochInputs(
            netuid=netuid, block=E, n=n, kappa=kappa, activity_cutoff=activity_cutoff(hp),
            stake=[_amount(a.total_stake) for a in m0.neurons],
            validator_permit=[bool(a.validator_permit) for a in m0.neurons],
            last_update=[int(a.last_update) for a in m0.neurons],
            block_at_registration=[int(a.block_at_registration) for a in m0.neurons],
            weights={int(v): {int(u): float(w) for u, w in row.items()} for v, row in weights.items()},
            chain_incentive=[a / U16 for a in inc][:n], owner_uid=owner_uid,
            meta={"tempo": int(hp.get("tempo") or 0), "yuma_version": hp.get("yuma_version"),
                  "epoch_consensus": hp.get("epoch_consensus"), "commit_reveal": bool(hp.get("commit_reveal_weights_enabled")),
                  "hotkeys": [str(a.hotkey) for a in m0.neurons], "chain_incentive_u16": inc,
                  "hyperparameters": {k: (v if isinstance(v, (int, float, str, bool, type(None))) else str(v)) for k, v in hp.items()}})
        with gzip.open(p, "wt") as f:
            json.dump(dataclasses.asdict(x), f)
        return x

    def native_dump(self, netuid: int, E: int) -> dict:
        """Raw-storage dump of epoch block E for the native runner (yumareplay.native.dump), cached."""
        from . import native as N
        p = self.root / "native" / f"{netuid}_{E}.json.gz"
        if p.exists():
            self.stats["cached"] += 1
            return N.load(p)
        if self.offline:
            raise CacheMiss(f"offline: native dump {netuid}@{E}")
        t0 = time.time()
        d = N.dump(netuid, E, log=lambda m: _log(native_dump=f"{netuid}@{E}", msg=m[:160]))
        self.stats["live"] += int(d.get("rpc_calls") or 0)
        N.save(d, p)
        _log(native_dump=f"{netuid}@{E}", seconds=round(time.time() - t0, 1), rpc_calls=d.get("rpc_calls"))
        return d

    # ------------------------------------------------------------------------------------------ run memo
    def run_memo(self, key: dict, fn):
        """Memoise a deterministic native replay (same dump, tag and overrides -> same output)."""
        h = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:32]
        p = self.root / "runs" / f"{h}.json"
        if p.exists() and not os.environ.get("YUMA_WHY_NO_MEMO"):
            self.stats["cached"] += 1
            return json.loads(p.read_text())
        v = fn()
        p.write_text(json.dumps(v))
        return v


# ----------------------------------------------------------------------------------------------- pay index lookup
def series_pos(blocks, seen_until, tempo, block: int) -> int | None:
    """Index of the epoch in force at `block` in a pay-index series (epoch blocks ascending, read up to seen_until), or
    None when the series cannot answer: before its first epoch, past what was read, or a hole in the scan around that
    block (two epochs further apart than tempo + 1: the scan missed one)."""
    import bisect as _b
    if blocks is None or len(blocks) == 0 or tempo is None or seen_until is None:
        return None
    if block < blocks[0] or block > int(seen_until):
        return None
    i = _b.bisect_right(blocks, block) - 1
    if i + 1 < len(blocks) and blocks[i + 1] - blocks[i] > int(tempo) + 1:
        return None
    return i


# ----------------------------------------------------------------------------------------------- ss58
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def ss58(pub_hex: str, prefix: int = 42) -> str:
    """SS58 address of a 32-byte public key (hex, with or without 0x)."""
    pub = bytes.fromhex(pub_hex[2:] if pub_hex.startswith("0x") else pub_hex)
    body = bytes([prefix]) + pub
    chk = hashlib.blake2b(b"SS58PRE" + body, digest_size=64).digest()[:2]
    raw = body + chk
    n = int.from_bytes(raw, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = _B58[r] + out
    return "1" * (len(raw) - len(raw.lstrip(b"\0"))) + out


def ss58_pub(addr: str) -> str:
    """Public key hex (no 0x) of an SS58 address."""
    n = 0
    for c in addr:
        n = n * 58 + _B58.index(c)
    raw = n.to_bytes(35, "big")
    return raw[1:33].hex()
