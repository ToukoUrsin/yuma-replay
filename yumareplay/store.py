"""Epoch input cache: a bundled snapshot (data/epochs) plus live refreshes from the chain."""
from __future__ import annotations

import gzip, json, threading, time
from pathlib import Path

from .bonds import BondInputs
from .yuma import EpochInputs

DATA = Path(__file__).resolve().parents[1] / "data" / "epochs"
HISTORY = DATA.parent / "history"
BONDS = DATA.parent / "bonds"
KEEP = 6           # live epochs kept in memory per subnet
PINNED_MAX = 64    # epochs read for block-pinned links, kept in memory across all subnets (oldest dropped first)
READS_PER_MIN = 30 # chain reads for block-pinned links, across all visitors
CURRENT_TTL = 60   # seconds a pre-flight read of the chain head is reused
CURRENT_STALE = 900   # pre-flight falls back to a head read this recent (seconds) rather than fail
CURRENT_MAX = 8    # subnets whose head state is kept for pre-flight
STALE_S = 3 * 3600 # a default view older than this is re-read when a visitor opens the subnet
IDLE_RECONNECT_S = 45   # a chain socket idle this long (or across a machine suspend) is usually dead: reconnect first
FRESHEN_TIMEOUT_S = 120 # the background refresher gives up on one subnet's read after this and reconnects
HEAD_TTL = 30      # seconds the chain head block number is reused (for "≈ N min ago" on the pages)


class Store:
    def __init__(self, data_dir: Path = DATA, min_refresh_s: float = 120.0):
        self.data_dir = data_dir
        self.cache: dict[int, EpochInputs] = {}
        self._snapshot: dict[int, EpochInputs] = {}
        self.fetched_at: dict[int, float] = {}   # netuid -> time of the last live read that succeeded
        self.locks: dict[int, threading.Lock] = {}
        self.min_refresh_s = min_refresh_s
        self._st = None
        self._st_head = None                      # pre-flight's own connection and lock: a slow epoch read never blocks it
        self._head_lock = threading.Lock()
        self._freshening: set[int] = set()
        self._hist: dict[int, list[EpochInputs]] = {}
        self.live: dict[int, dict[int, EpochInputs]] = {}      # netuid -> block -> epoch read live
        self.latest: dict[int, EpochInputs] = {}               # netuid -> newest epoch read live (never the default view)
        self._bonds: dict[tuple[int, int], BondInputs | None] = {}
        self.pinned: dict[tuple[int, int], EpochInputs] = {}  # (netuid, block) -> epoch read for a pinned link; never part of history
        self._reads: list[float] = []
        self._read_lock = threading.Lock()
        self._rl = threading.Lock()
        self._current: dict[int, tuple[float, object, object, dict]] = {}   # netuid -> (read time, x, bonds, info)
        self.view_read_at: dict[int, float] = {}   # netuid -> when the default view was last replaced by a live read
        self._fresh_ev: dict[int, threading.Event] = {}   # netuid -> set when its running background freshen ends
        self._st_used = 0.0       # last time self._st answered (a long-idle socket is replaced before use)
        self._st_head_used = 0.0
        self._head: tuple[float, int] | None = None
        self._permits: dict[int, tuple[float, list[bool]]] = {}
        self.warm_state: dict = {}   # what the background refresher is doing (shown by /api/health)
        self._load()

    def _load(self):
        if not self.data_dir.exists():
            return
        for f in sorted(self.data_dir.glob("*.json")):
            try:
                x = EpochInputs.from_dict(json.loads(f.read_text()))
                self.cache[x.netuid] = x
                self._snapshot[x.netuid] = x
            except Exception:
                continue

    def netuids(self) -> list[int]:
        return sorted(self.cache)

    def get(self, netuid: int) -> EpochInputs | None:
        """The bundled epoch: what every visitor sees by default, so shared links and the docs stay stable.
        Epochs read live are reached through refresh() and block-pinned links."""
        return self.cache.get(netuid)

    def bonds(self, netuid: int, block: int) -> BondInputs | None:
        """Bond inputs for one epoch: bundled for the snapshot, read with the epoch for live epochs."""
        key = (netuid, block)
        if key not in self._bonds:
            f = BONDS / f"{netuid}.json.gz"
            b = None
            try:
                if f.exists():
                    b = BondInputs.load(f)
                    b = b if b.block == block else None
            except Exception:
                b = None
            self._bonds[key] = b
        return self._bonds[key]

    def at(self, netuid: int, block: int) -> tuple[EpochInputs | None, str]:
        """The epoch of `netuid` at `block` exactly: from memory, the snapshot, history, or re-read from the chain."""
        x = self.cache.get(netuid)
        if x is not None and x.block == block:
            return x, "ok"
        s = self._snapshot.get(netuid)
        if s is not None and s.block == block:
            return s, "ok"
        if block in self.live.get(netuid, {}):
            return self.live[netuid][block], "ok"
        if (netuid, block) in self.pinned:
            self.pinned[(netuid, block)] = self.pinned.pop((netuid, block))   # most recently used last
            return self.pinned[(netuid, block)], "ok"
        for h in self.history(netuid):
            if h.block == block:
                if (netuid, block) not in self._bonds and self._take_read():
                    self._bonds[(netuid, block)] = self._chain_bonds(netuid, block)   # recorded history has no bonds; read once
                return h, "ok"
        if not self._take_read():
            return None, "busy"
        from . import chain
        with self._read_lock:   # one chain read at a time
            try:
                y = chain.fetch_epoch_inputs(self._conn(), netuid, before_block=block)
            except Exception as e:
                self._st = None
                return None, f"chain error: {type(e).__name__}"
        if y is None or y.block != block:
            return None, f"no epoch of subnet {netuid} ran at block {block}"
        self._bonds[(netuid, block)] = self._chain_bonds(netuid, block)
        self.pinned[(netuid, block)] = y
        while len(self.pinned) > PINNED_MAX:
            old = next(iter(self.pinned))
            self.pinned.pop(old)
            self._bonds.pop(old, None)
        return y, "ok"

    def _conn(self):
        """The shared chain connection for epoch reads, replaced when it sat idle long enough to be dead."""
        from . import chain
        if self._st is None or time.time() - self._st_used > IDLE_RECONNECT_S:
            self._st = chain.connect()
        self._st_used = time.time()
        return self._st

    def _conn_head(self):
        from . import chain
        if self._st_head is None or time.time() - self._st_head_used > IDLE_RECONNECT_S:
            self._st_head = chain.connect()
        self._st_head_used = time.time()
        return self._st_head

    def _take_read(self, bucket: str = "pinned") -> bool:
        """Rate limit for chain reads: READS_PER_MIN a minute across all visitors, per bucket (block-pinned links and
        pre-flight head reads have separate budgets, so one cannot starve the other)."""
        now = time.time()
        with self._rl:
            attr = "_reads" if bucket == "pinned" else "_reads_" + bucket
            q = [t for t in getattr(self, attr, []) if now - t < 60]
            ok = len(q) < READS_PER_MIN
            if ok:
                q.append(now)
            setattr(self, attr, q)
            return ok

    def _chain_bonds(self, netuid: int, block: int) -> BondInputs | None:
        from . import chain
        with self._read_lock:
            try:
                return chain.fetch_bonds(self._conn(), netuid, block)
            except Exception:
                return None

    def _remember(self, x: EpochInputs, b: BondInputs | None = None):
        d = self.live.setdefault(x.netuid, {})
        d[x.block] = x
        for k in sorted(d)[:-KEEP]:
            d.pop(k, None)
        if b is not None:
            self._bonds[(x.netuid, x.block)] = b

    def history(self, netuid: int, upto: int | None = None) -> list[EpochInputs]:
        """Recorded past epochs, the snapshot and the latest-epoch reads since, oldest first. Epochs read only for a
        block-pinned link are not added, so one visitor's links never change what another visitor's history shows."""
        if netuid not in self._hist:
            f = self.data_dir.parent / "history" / f"{netuid}.json.gz"
            try:
                self._hist[netuid] = [EpochInputs.from_dict(e) for e in json.load(gzip.open(f, "rt"))] if f.exists() else []
            except Exception:
                self._hist[netuid] = []
        cur = self.cache.get(netuid)
        if cur is None:
            return []
        seen = {}
        top = cur.block if upto is None else upto
        snap = [self._snapshot[netuid]] if netuid in self._snapshot else []   # the bundled epoch stays in history after a refresh
        for x in self._hist[netuid] + snap + [cur] + list(self.live.get(netuid, {}).values()):
            if x.block <= top:
                seen[x.block] = x
        return [seen[k] for k in sorted(seen)]

    def source(self, netuid: int) -> dict:
        """Where the cached epoch for a subnet came from: the bundled recording or a live read (and when)."""
        x = self.cache.get(netuid)
        kind = "live" if netuid in self.view_read_at else "snapshot"
        return {"kind": kind, "read_at": (x.meta.get("recorded_at") if x else None)}

    def stale(self, netuid: int) -> bool:
        t = self.view_read_at.get(netuid)
        if t is None:
            x = self.cache.get(netuid)
            try:
                t = time.mktime(time.strptime(x.meta.get("recorded_at"), "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
            except Exception:
                t = 0
        return time.time() - t > STALE_S

    def freshen(self, netuid: int) -> str:
        """Make the subnet's default view its newest epoch on chain (bit-exact checks still compare with what the chain
        stored at that epoch). Rate-limited with the pinned-link reads; keeps one epoch per subnet in memory."""
        if netuid not in self.cache or not self._take_read():
            return "busy"
        x, status = self.refresh(netuid)   # a newer epoch becomes the default view there
        if x is not None and x.block >= self.cache[netuid].block:
            self.view_read_at[netuid] = time.time()   # checked now: still the newest epoch on chain
        return status

    def freshen_later(self, netuid: int) -> threading.Event | None:
        """freshen() in a background thread, once at a time per subnet. Returns an event set when that read ends (None
        when the background refresher is reading this subnet already), so a request may wait a few seconds for it."""
        with self._rl:
            if netuid in self._freshening:
                return self._fresh_ev.get(netuid)
            self._freshening.add(netuid)
            ev = self._fresh_ev[netuid] = threading.Event()

        def run():
            try:
                self.freshen(netuid)
            finally:
                self._freshening.discard(netuid)
                ev.set()
        threading.Thread(target=run, daemon=True).start()
        return ev

    def warm(self, every_s: float = 6.0, rss_cap_mb: float = 360.0) -> None:
        """Background loop for the deployed site: move each subnet's default view to its newest epoch on chain, the
        stalest first, one every few seconds (so /api/subnets and every first view are fresh within minutes of a start).
        Pauses while memory is near the VM's limit."""
        import os

        def rss_mb() -> float:
            try:
                return int(open("/proc/self/statm").read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 2**20
            except Exception:
                return 0.0

        tried: dict[int, float] = {}   # a subnet whose read failed waits its turn again instead of being retried at once

        def age(n: int) -> float:
            return max(self.view_read_at.get(n, 0.0), tried.get(n, 0.0))

        def trim():
            import gc
            gc.collect()
            try:   # hand freed heap back to the OS, so one burst of debugger work does not pause the refresher for good
                import ctypes
                ctypes.CDLL("libc.so.6").malloc_trim(0)
            except Exception:
                pass

        st = self.warm_state
        st.update(running=True, every_s=every_s, rss_cap_mb=rss_cap_mb, done=0, failed=0, paused_for_memory=0)

        def run():
            time.sleep(20)
            while True:
                try:
                    if rss_mb() >= rss_cap_mb:
                        trim()
                    st["rss_mb"] = round(rss_mb())
                    if st["rss_mb"] < rss_cap_mb:
                        todo = [n for n in self.netuids() if self.stale(n) and n not in self._freshening]
                        st["stale"] = len(todo)
                        if todo:
                            n = min(todo, key=age)   # the stalest first (never-read subnets before re-reads)
                            tried[n] = time.time()
                            st.update(reading=n, since=time.time())
                            ev = self.freshen_later(n)
                            if ev is not None and not ev.wait(FRESHEN_TIMEOUT_S):
                                # a read hung (a dead socket after a suspend): close the connection, which ends the hung
                                # read, and the next read reconnects
                                old, self._st = self._st, None
                                try:
                                    old.close()
                                except Exception:
                                    pass
                                st["failed"] += 1
                            else:
                                st["done"] += 1
                            st.pop("reading", None)
                    else:
                        st["paused_for_memory"] += 1
                except Exception:
                    st["failed"] = st.get("failed", 0) + 1
                time.sleep(every_s)
        threading.Thread(target=run, daemon=True).start()

    def current(self, netuid: int):
        """The chain head as inputs of the subnet's next epoch (for pre-flight): (x, bonds, info, status)."""
        hit = self._current.get(netuid)
        if hit and time.time() - hit[0] < CURRENT_TTL:
            return hit[1], hit[2], hit[3], "recent"
        # when the read budget is spent or the chain errs, a read under CURRENT_STALE seconds old beats an error
        fallback = hit if hit and time.time() - hit[0] < CURRENT_STALE else None
        if not self._take_read("head"):
            return (fallback[1], fallback[2], fallback[3], "stale") if fallback else (None, None, None, "busy")
        from . import chain
        with self._head_lock:
            again = self._current.get(netuid)   # another request may have read it while this one waited
            if again and time.time() - again[0] < CURRENT_TTL:
                return again[1], again[2], again[3], "recent"
            try:
                x, bd, info = chain.fetch_current_inputs(self._conn_head(), netuid)
            except Exception as e:
                self._st_head = None
                if fallback:
                    return fallback[1], fallback[2], fallback[3], "stale"
                return None, None, None, f"chain error: {type(e).__name__}"
        if x is None:
            return None, None, None, "subnet not found"
        b = BondInputs.from_dict(bd)
        self._current[netuid] = (time.time(), x, b, info)
        while len(self._current) > CURRENT_MAX:
            self._current.pop(min(self._current, key=lambda k: self._current[k][0]))
        return x, b, info, "live"

    def head_block(self, wait_s: float = 3.0) -> tuple[int | None, float | None]:
        """(chain head block number, when it was read), reused for HEAD_TTL seconds; (None, None) when the chain does not
        answer within wait_s (a pre-flight read holding the connection is not waited on longer)."""
        hit = self._head
        if hit and time.time() - hit[0] < HEAD_TTL:
            return hit[1], hit[0]
        if not self._head_lock.acquire(timeout=wait_s):
            return (hit[1], hit[0]) if hit else (None, None)
        try:
            from . import chain
            h = chain.head_block(self._conn_head())
            self._head = (time.time(), int(h))
            return self._head[1], self._head[0]
        except Exception:
            self._st_head = None
            return (hit[1], hit[0]) if hit else (None, None)
        finally:
            self._head_lock.release()

    def permits(self, netuid: int, wait_s: float = 2.0) -> tuple[list[bool] | None, str]:
        """Validator permits of a subnet without reading the whole subnet: (permits, where from). From a pre-flight head
        read under CURRENT_STALE seconds old, else one storage read at the head (reused CURRENT_TTL seconds), else the
        newest epoch held. (None, "") when nothing is held."""
        hit = self._current.get(netuid)
        if hit and time.time() - hit[0] < CURRENT_STALE:
            return list(hit[1].validator_permit), f"the chain head read {int(time.time() - hit[0])} s ago (block {hit[3]['head']:,})"
        p = self._permits.get(netuid)
        if p and time.time() - p[0] < CURRENT_TTL:
            return p[1], "the chain head"
        if self._head_lock.acquire(timeout=wait_s):
            try:
                from . import chain
                v = chain.fetch_permits(self._conn_head(), netuid)
                if v:
                    self._permits[netuid] = (time.time(), v)
                    return v, "the chain head"
            except Exception:
                self._st_head = None
            finally:
                self._head_lock.release()
        x = self.get(netuid)
        if x is None:
            return None, ""
        return list(x.validator_permit), f"the epoch at block {x.block:,} we hold"

    def current_age(self, netuid: int) -> float | None:
        hit = self._current.get(netuid)
        return None if not hit else time.time() - hit[0]

    def read_at(self, netuid: int) -> str | None:
        t = self.fetched_at.get(netuid)
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if t else None

    def refresh(self, netuid: int) -> tuple[EpochInputs | None, str]:
        """Fetch the latest epoch from the chain; at most once per min_refresh_s per subnet."""
        lock = self.locks.setdefault(netuid, threading.Lock())
        with lock:
            last = self.fetched_at.get(netuid, 0)
            if time.time() - last < self.min_refresh_s and netuid in self.latest:
                return self.latest[netuid], "recent"
            from . import chain  # imported lazily: keeps cold start fast
            try:
                x = chain.fetch_epoch_inputs(self._conn(), netuid)
            except Exception as e:
                self._st = None
                return None, f"chain error: {type(e).__name__}"
            if x is None:
                return None, "subnet not found"
            self.fetched_at[netuid] = time.time()
            prev = self.latest.get(netuid, self.cache.get(netuid))
            same = prev is not None and prev.block == x.block
            b = None
            try:
                b = chain.fetch_bonds(self._st, netuid, x.block)
            except Exception:
                b = None
            self._remember(x, b)
            self.latest[netuid] = x
            old = self.cache.get(netuid)
            if old is None or x.block >= old.block:
                # the newest epoch read is the default view from now on, so the default view is never older than the
                # newest epoch history and /api/explain hold (block-pinned links stay pinned)
                self.cache[netuid] = x
                self.view_read_at[netuid] = self.fetched_at[netuid]
                if old is not None and old.block != x.block and old is not self._snapshot.get(netuid) and old.block not in self.live.get(netuid, {}):
                    self._bonds.pop((netuid, old.block), None)
            return x, "same" if same else "live"
