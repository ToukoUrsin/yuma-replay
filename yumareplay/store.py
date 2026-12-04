"""Epoch input cache: a bundled snapshot (data/epochs) plus live refreshes from the chain."""
from __future__ import annotations

import gzip, json, threading, time
from pathlib import Path

from .yuma import EpochInputs

DATA = Path(__file__).resolve().parents[1] / "data" / "epochs"
HISTORY = DATA.parent / "history"


class Store:
    def __init__(self, data_dir: Path = DATA, min_refresh_s: float = 120.0):
        self.data_dir = data_dir
        self.cache: dict[int, EpochInputs] = {}
        self.fetched_at: dict[int, float] = {}   # netuid -> time of the last live read that succeeded
        self.locks: dict[int, threading.Lock] = {}
        self.min_refresh_s = min_refresh_s
        self._st = None
        self._hist: dict[int, list[EpochInputs]] = {}
        self._load()

    def _load(self):
        if not self.data_dir.exists():
            return
        for f in sorted(self.data_dir.glob("*.json")):
            try:
                x = EpochInputs.from_dict(json.loads(f.read_text()))
                self.cache[x.netuid] = x
            except Exception:
                continue

    def netuids(self) -> list[int]:
        return sorted(self.cache)

    def get(self, netuid: int) -> EpochInputs | None:
        return self.cache.get(netuid)

    def history(self, netuid: int) -> list[EpochInputs]:
        """Recorded past epochs (oldest first) followed by the current one."""
        if netuid not in self._hist:
            f = self.data_dir.parent / "history" / f"{netuid}.json.gz"
            try:
                self._hist[netuid] = [EpochInputs.from_dict(e) for e in json.load(gzip.open(f, "rt"))] if f.exists() else []
            except Exception:
                self._hist[netuid] = []
        cur = self.cache.get(netuid)
        if cur is None:
            return []
        return [x for x in self._hist[netuid] if x.block < cur.block] + [cur]

    def source(self, netuid: int) -> dict:
        """Where the cached epoch for a subnet came from: the bundled recording or a live read (and when)."""
        x = self.cache.get(netuid)
        if netuid in self.fetched_at:
            return {"kind": "live", "read_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.fetched_at[netuid]))}
        return {"kind": "snapshot", "read_at": (x.meta.get("recorded_at") if x else None)}

    def refresh(self, netuid: int) -> tuple[EpochInputs | None, str]:
        """Fetch the latest epoch from the chain; at most once per min_refresh_s per subnet."""
        lock = self.locks.setdefault(netuid, threading.Lock())
        with lock:
            last = self.fetched_at.get(netuid, 0)
            if time.time() - last < self.min_refresh_s and netuid in self.cache:
                return self.cache[netuid], "live"
            from . import chain  # imported lazily: keeps cold start fast
            if self._st is None:
                self._st = chain.connect()
            try:
                x = chain.fetch_epoch_inputs(self._st, netuid)
            except Exception as e:
                self._st = None
                return self.cache.get(netuid), f"chain error: {type(e).__name__}"
            self.fetched_at[netuid] = time.time()
            if x is None:
                return self.cache.get(netuid), "subnet not found"
            self.cache[netuid] = x
            return x, "live"
