"""Live reads at the chain head for the Yuma Debugger's front door and verdict pages.

The pay index (data/index/) is a snapshot that can be a day old; who holds a UID changes faster than that. These reads
answer "which UIDs does this hotkey hold now", "who holds this UID now, since which block" and "which hotkeys does this
coldkey own" from a plain finney node (head state needs no archive): one batched storage read each, cached a minute,
one at a time on one connection, a few seconds at most. On any failure they return None and the caller falls back to
the pay index and says so. YUMA_WHY_OFFLINE=1 (tests) or YR_HEAD_OFF=1 turns them off.
"""
from __future__ import annotations

import json, os, sys, threading, time
from concurrent.futures import ThreadPoolExecutor

TTL_S = 60.0          # head facts are reused this long (a block is 12 s; registrations are rarer than that)
NETS_TTL_S = 600.0    # the list of subnets changes rarely
TIMEOUT_S = 8.0
IDLE_RECONNECT_S = 45.0
MAX_NETUID = 256
MAX_COLD_HOTKEYS = 32


def _log(**kw):
    if not os.environ.get("YUMA_WHY_QUIET"):
        print(json.dumps({"head": kw}, default=str), file=sys.stderr, flush=True)


class Head:
    def __init__(self):
        self._st = None
        self._used = 0.0
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="head")
        self._cache: dict = {}
        self._lock = threading.Lock()
        self._nets: tuple[float, list[int]] | None = None

    def off(self) -> bool:
        return os.environ.get("YUMA_WHY_OFFLINE") == "1" or os.environ.get("YR_HEAD_OFF") == "1"

    # ------------------------------------------------------------------------------------------ plumbing
    def _conn(self):
        if self._st is None or time.time() - self._used > IDLE_RECONNECT_S:
            from . import chain
            self._st = chain.connect(os.environ.get("YR_HEAD_NETWORK") or None)
        self._used = time.time()
        return self._st

    def _read(self, key, fn, ttl: float = TTL_S):
        """fn(view, head) on the head connection, cached `ttl` seconds; None when the chain does not answer in time."""
        if self.off():
            return None
        now = time.time()
        with self._lock:
            hit = self._cache.get(key)
            if hit and now - hit[0] < ttl:
                return hit[1]

        def go():
            st = self._conn()
            h = int(st.block)
            return fn(st.at(h), h)
        try:
            v = self._pool.submit(go).result(timeout=TIMEOUT_S)
        except Exception as e:  # noqa: BLE001 - a timeout or any SDK error: the caller falls back to the index
            self._st = None
            _log(read=str(key)[:80], error=repr(e)[:200])
            return None
        with self._lock:
            if len(self._cache) > 4000:
                self._cache.clear()
            self._cache[key] = (now, v)
        return v

    @staticmethod
    def _q():
        from bittensor._generated import storage as S
        return S.SubtensorModule

    def _netuids(self, view) -> list[int]:
        if self._nets and time.time() - self._nets[0] < NETS_TTL_S:
            return self._nets[1]
        from .chain import _plain
        nets = list(range(MAX_NETUID + 1))
        added = view.query_batch(self._q().NetworksAdded, [[n] for n in nets])
        out = [n for n, a in zip(nets, added) if bool(_plain(a))]
        self._nets = (time.time(), out)
        return out

    def _uids_of(self, view, hk: str) -> list[list[int]]:
        """[[netuid, uid, block_at_registration]] of every subnet where `hk` holds a UID (root SN0 included)."""
        from .chain import _plain
        M = self._q()
        nets = self._netuids(view)
        got = [(n, int(_plain(u))) for n, u in zip(nets, view.query_batch(M.Uids, [[n, hk] for n in nets])) if _plain(u) is not None]
        if not got:
            return []
        regs = view.query_batch(M.BlockAtRegistration, [[n, u] for n, u in got])
        return [[n, u, int(_plain(r) or 0)] for (n, u), r in zip(got, regs)]

    # ------------------------------------------------------------------------------------------ reads
    def hotkey_uids(self, hk: str) -> dict | None:
        """{"head", "uids": [[netuid, uid, registered_at]]}: where this hotkey holds a UID at the head."""
        return self._read(("hk", hk), lambda v, h: {"head": h, "uids": self._uids_of(v, hk)})

    def uid_holder(self, n: int, u: int) -> dict | None:
        """{"head", "hotkey", "registered_at", "n", "exists"}: who holds SN n UID u at the head, since which block."""
        def fn(v, h):
            from .chain import _plain
            M = self._q()
            k, r, cnt = (_plain(x) for x in (v.query_batch(M.Keys, [[n, u]])[0], v.query_batch(M.BlockAtRegistration, [[n, u]])[0],
                                             v.query_batch(M.SubnetworkN, [[n]])[0]))
            exists, cnt = n in self._netuids(v), int(cnt or 0)
            held = exists and u < cnt and k   # past SubnetworkN (or on no subnet) Keys reads its default, the zero key
            return {"head": h, "hotkey": str(k) if held else None, "registered_at": int(r or 0) if held else None, "n": cnt,
                    "exists": exists}
        return self._read(("uid", n, u), fn)

    def coldkey(self, ck: str) -> dict | None:
        """{"head", "hotkeys": [{"hotkey", "uids": [[netuid, uid, registered_at]]}]}: hotkeys this coldkey owns or
        stakes to (OwnedHotkeys, then StakingHotkeys), each with the UIDs it holds now. Empty when it owns none."""
        def fn(v, h):
            from .chain import _plain
            M = self._q()
            owned = [str(x) for x in (_plain(v.query(M.OwnedHotkeys, [ck])) or [])]
            staking = [str(x) for x in (_plain(v.query(M.StakingHotkeys, [ck])) or []) if str(x) not in owned]
            hks = (owned + staking)[:MAX_COLD_HOTKEYS]
            return {"head": h, "owned": len(owned), "hotkeys": [{"hotkey": k, "owned": k in owned, "uids": self._uids_of(v, k)} for k in hks]}
        return self._read(("ck", ck), fn)

    def roles(self, n: int) -> dict | None:
        """{"head", "permit", "stake_weight", "dividends", "incentive"}: SN n's per-UID vectors at the head, what
        yumareplay.why.role_rule needs to tell a validator (asked about its dividends) from a miner. Cached 5 minutes."""
        def fn(v, h):
            from .chain import _vec
            M = self._q()
            got = {k: _vec(v.query_batch(getattr(M, item), [[n]])[0]) for k, item in
                   (("permit", "ValidatorPermit"), ("stake_weight", "StakeWeight"), ("dividends", "Dividends"), ("incentive", "Incentive"))}
            return {"head": h, **got}
        return self._read(("roles", n), fn, ttl=300.0)

    def roles_many(self, nets: list[int]) -> dict | None:
        """{netuid: roles(netuid) without "head"} for several subnets in one batched read per item (a hotkey on many
        subnets: the front door labels each match as a validator or a miner). Cached 5 minutes."""
        nets = sorted(set(int(n) for n in nets))
        if not nets:
            return {}

        def fn(v, h):
            from .chain import _vec
            M = self._q()
            got = {k: v.query_batch(getattr(M, item), [[n] for n in nets]) for k, item in
                   (("permit", "ValidatorPermit"), ("stake_weight", "StakeWeight"), ("dividends", "Dividends"), ("incentive", "Incentive"))}
            return {n: {k: _vec(got[k][i]) for k in got} for i, n in enumerate(nets)}
        return self._read(("roles_many", tuple(nets)), fn, ttl=300.0)


HEAD = Head()
