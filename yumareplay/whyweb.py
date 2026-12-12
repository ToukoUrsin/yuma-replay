"""Hosted Yuma Debugger: front door, verdict pages, recent drops, and server-side `yuma why` jobs.

Answers come from, in order: a verdict precomputed and bundled in the image (data/whys/), a verdict computed on this
machine earlier (cache dir results/), or a new job that runs the same engine as the CLI (yumareplay.why) with archive
reads cached on disk. Pay history (bisect) is read from the bundled pay index (data/index/) when it covers the blocks.
"""
from __future__ import annotations

import collections, json, os, queue, re, threading, time, uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse

from . import whyask, whydata
from .whydata import Archive
from .whyhead import HEAD

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
DATA = Path(os.environ.get("YUMA_WEB_DATA") or ROOT / "data")
SS58 = re.compile(r"5[1-9A-HJ-NP-Za-km-z]{46,48}")
router = APIRouter()
# Native dumps of E2 then E1, one at a time: measured on this app (11.12), two dumps side by side took 27-28 s each
# against 8.3 s alone (the public archive slows concurrent historical reads from one IP).
_POOL = ThreadPoolExecutor(1, thread_name_prefix="prefetch")
_PREFETCH: dict = {}


# ============================================================================================ pay index
class Index:
    """Stored Incentive of every subnet at every epoch of the scan window (scripts/index/), plus head facts and drops.
    The bundled copy (data/index/) is extended in the background while the app runs (IndexRefresher); the extended copy
    is kept in the cache dir (index/) and used at the next start when it reaches further than the bundled one."""

    def __init__(self, root: Path, live_root: Path | None = None):
        self.root = root
        self.live_root = live_root
        self._meta = self._npz = None
        self._lock = threading.Lock()

    def _read(self, root: Path):
        p = root / "meta.json"
        if not p.exists():
            return None, {}
        import numpy as np
        meta = json.loads(p.read_text())
        q = root / "pay.npz"
        return meta, ({k: v for k, v in np.load(q).items()} if q.exists() else {})

    def _load(self):
        with self._lock:
            if self._meta is None:
                meta, npz = self._read(self.root)
                if self.live_root is not None:
                    try:
                        m2, z2 = self._read(self.live_root)
                        if m2 and (m2.get("last_point") or 0) > ((meta or {}).get("last_point") or 0):
                            meta, npz = m2, z2
                    except Exception:  # noqa: BLE001 - a half-written live copy: the bundled one
                        pass
                self._set(meta or {"drops": [], "hotkeys": {}, "coverage": {}}, npz)

    def _set(self, meta: dict, npz: dict):
        hk, by = {}, {}
        for n, hs in meta.get("hotkeys", {}).items():
            for u, h in enumerate(hs):
                if h:
                    hk.setdefault(h, []).append((int(n), u))
        for d in meta.get("drops", []):
            by.setdefault((d["netuid"], d["uid"]), []).append(d)
        self._meta, self._npz, self._hk, self._drops_by = meta, npz, hk, by

    def swap(self, meta: dict, npz: dict):
        """Replace the index with a refreshed one (one assignment each: readers see the old or the new copy)."""
        with self._lock:
            self._set(meta, npz)

    @property
    def meta(self) -> dict:
        self._load()
        return self._meta

    def ok(self) -> bool:
        return bool(self.meta.get("coverage"))

    def by_hotkey(self, hk: str) -> list[tuple[int, int]]:
        self._load()
        return self._hk.get(hk, [])

    def hotkey(self, n: int, u: int) -> str | None:
        hs = self.meta.get("hotkeys", {}).get(str(n)) or []
        return hs[u] if u < len(hs) else None

    def n_uids(self, n: int) -> int | None:
        hs = self.meta.get("hotkeys", {}).get(str(n))
        return len(hs) if hs is not None else None

    def drops_for(self, n: int, u: int) -> list[dict]:
        self._load()
        return self._drops_by.get((n, u), [])

    def _epoch_idx(self, n: int, block: int):
        b = self._npz.get(f"b{n}")
        if b is None or not len(b):
            return None
        return whydata.series_pos(b, int(self._npz[f"x{n}"][0]), int(self.meta["coverage"][str(n)]["tempo"]), block)

    def last_epoch(self, n: int, block: int) -> int | None:
        self._load()
        i = self._epoch_idx(n, block)
        return None if i is None else int(self._npz[f"b{n}"][i])

    def incentive(self, n: int, block: int) -> list[int] | None:
        self._load()
        i = self._epoch_idx(n, block)
        if i is None:
            return None
        k = int(self._npz[f"l{n}"][i])
        return [int(x) for x in self._npz[f"i{n}"][i][:k]]

    def series(self, n: int, u: int) -> dict | None:
        self._load()
        b = self._npz.get(f"b{n}")
        if b is None or u >= 256:
            return None
        m = self._npz[f"i{n}"]
        return {"blocks": [int(x) for x in b], "u16": [int(x) for x in m[:, u]], "seen_until": int(self._npz[f"x{n}"][0]),
                "tempo": int(self.meta["coverage"][str(n)]["tempo"])}


# ============================================================================================ index refresh
REFRESH_EVERY_S = float(os.environ.get("YR_INDEX_EVERY_S") or 900)   # a new pass this often while the app runs
RETRY_S = 120.0                    # after a failed pass
FACTS_EVERY_BLOCKS = 300           # hotkeys and registration blocks (the drop rule's "same holder") re-read this often
MAX_POINTS = 1500                  # sample blocks per pass; a longer gap is closed over several passes
DROP_MIN_U16, DROP_REL = 1000, 0.30  # scripts/index/merge.py's rule


class ChainReader:
    """Batched storage reads at past blocks from the public archive (the index scan's reads, scripts/index/)."""

    def __init__(self):
        import bittensor as bt
        self.st = bt.Subtensor(os.environ.get("YR_NETWORK") or "archive")
        self.requests = 0

    def head(self) -> int:
        return int(self.st.block)

    def batch(self, block: int, item: str, params: list) -> list:
        from bittensor._generated import storage as S
        it = getattr(S.SubtensorModule, item)
        for i, wait in enumerate((3, 10, 30, 0)):
            try:
                self.requests += 1
                return self.st.at(block).query_batch(it, params)
            except Exception:  # noqa: BLE001 - the archive refuses heavy use now and then: wait and retry, then give up
                if not wait:
                    raise
                time.sleep(wait)


def refresh_index(index: "Index", rd, now: float | None = None) -> dict:
    """One incremental pass: read LastMechansimStepBlock and Incentive of every indexed subnet at every sample block after
    what the index has read (180 blocks apart, or the tempo when shorter), append the new epochs, add the drops among
    them (merge.py's rule), re-read hotkeys and registration blocks when they are older than FACTS_EVERY_BLOCKS, and
    swap the result in. Returns counts."""
    import numpy as np
    from .chain import _plain, _vec
    now = now or time.time()
    index._load()
    meta, npz = index._meta, index._npz
    cov = meta.get("coverage") or {}
    nets = sorted(int(n) for n in cov)
    end = rd.head() - 3
    tempo = {n: int((meta.get("tempo") or {}).get(str(n)) or cov[str(n)].get("tempo") or 360) for n in nets}
    due: dict[int, list[int]] = {}
    for n in nets:
        g = max(1, min(180, tempo[n]))  # scripts/index/build_index.py's grid: 180 blocks, or the tempo when shorter
        x0 = int(npz[f"x{n}"][0]) if f"x{n}" in npz else int(meta.get("last_point") or end)
        for X in range(x0 + g, end + 1, g):
            due.setdefault(X, []).append(n)
    xs = sorted(due)[:MAX_POINTS]
    new: dict[int, dict[int, list[int]]] = {}
    last_x: dict[int, int] = {}
    err = None
    done = 0
    for X in xs:
        ns = due[X]
        try:
            lms = rd.batch(X, "LastMechansimStepBlock", [[n] for n in ns])
            inc = rd.batch(X, "Incentive", [[n] for n in ns])
        except Exception as e:  # noqa: BLE001 - keep what was read; the next pass continues from here
            err = f"{type(e).__name__}: {str(e)[:160]}"
            break
        for n, l, i in zip(ns, lms, inc):
            l = int(_plain(l) or 0)
            if l:
                new.setdefault(n, {})[l] = _vec(i)[:256]
            last_x[n] = X
        done += 1
    hks = dict(meta.get("hotkeys") or {})
    reg = dict(meta.get("reg") or {})
    facts_at = int(meta.get("facts_head") or meta.get("head") or 0)
    top = max(last_x.values(), default=0)
    if top and top - facts_at > FACTS_EVERY_BLOCKS:
        try:
            for n in nets:
                k = int(_plain(rd.batch(top, "SubnetworkN", [[n]])[0]) or 0)
                if not k:
                    continue
                ps = [[n, u] for u in range(k)]
                hks[str(n)] = [str(_plain(v) or "") for v in rd.batch(top, "Keys", ps)]
                reg[str(n)] = [int(_plain(v) or 0) for v in rd.batch(top, "BlockAtRegistration", ps)]
            facts_at = top
        except Exception as e:  # noqa: BLE001 - the drops below then use the older facts
            err = err or f"facts: {type(e).__name__}: {str(e)[:160]}"
    arrays = dict(npz)
    cov2 = {k: dict(v) for k, v in cov.items()}
    owner = {int(k): v for k, v in (meta.get("owner_hotkey") or {}).items()}
    mech = {int(k): int(v or 1) for k, v in (meta.get("mechanisms") or {}).items()}
    cons = {int(k): str(v) for k, v in (meta.get("consensus") or {}).items()}
    crf = {int(k): bool(v) for k, v in (meta.get("commit_reveal") or {}).items()}
    added, drops = 0, []
    for n in nets:
        if n not in last_x:
            continue
        b_old = arrays.get(f"b{n}")
        b_old = b_old if b_old is not None else np.zeros(0, dtype=np.int64)
        tail = int(b_old[-1]) if len(b_old) else 0
        eps = sorted(e for e in new.get(n, {}) if e > tail)
        arrays[f"x{n}"] = np.array([last_x[n]], dtype=np.int64)
        c = cov2.setdefault(str(n), {"epochs": 0, "first": eps[0] if eps else 0, "tempo": tempo[n], "gaps": 0})
        c["seen_until"] = last_x[n]
        if not eps:
            continue
        m_new = np.zeros((len(eps), 256), dtype=np.uint16)
        l_new = np.zeros(len(eps), dtype=np.int16)
        for i, e in enumerate(eps):
            v = new[n][e]
            m_new[i, :len(v)] = v
            l_new[i] = len(v)
        m_old = arrays.get(f"i{n}")
        arrays[f"b{n}"] = np.concatenate([b_old, np.array(eps, dtype=np.int64)])
        arrays[f"i{n}"] = np.concatenate([m_old, m_new]) if m_old is not None else m_new
        arrays[f"l{n}"] = np.concatenate([arrays.get(f"l{n}", np.zeros(0, dtype=np.int16)), l_new])
        c.update(epochs=len(arrays[f"b{n}"]), last=eps[-1])
        added += len(eps)
        # drops among the new epochs (and the last old one before them)
        bl, M, L = arrays[f"b{n}"], arrays[f"i{n}"], arrays[f"l{n}"]
        eligible = mech.get(n, 1) == 1 and cons.get(n, "Yuma") in ("Yuma", "0")
        for i in range(max(0, len(b_old) - 1), len(bl) - 1):
            e1, e2 = int(bl[i]), int(bl[i + 1])
            if e2 - e1 > tempo[n] + 1 or not eligible:
                continue
            a1, a2 = M[i].astype(int), M[i + 1].astype(int)
            k = int(min(L[i], L[i + 1]))
            for u in np.nonzero((a1[:k] >= DROP_MIN_U16) & (a2[:k] <= (1 - DROP_REL) * a1[:k]))[0]:
                u = int(u)
                hk = (hks.get(str(n)) or [])[u] if u < len(hks.get(str(n)) or []) else ""
                r = (reg.get(str(n)) or [])[u] if u < len(reg.get(str(n)) or []) else 0
                if not hk or hk == owner.get(n) or not (0 < r <= e1):
                    continue
                drops.append({"netuid": n, "uid": u, "E1": e1, "E2": e2, "u16_E1": int(a1[u]), "u16_E2": int(a2[u]),
                              "rel_drop": round(float(1 - a2[u] / a1[u]), 4), "hotkey": hk, "commit_reveal": crf.get(n, False)})
    lp = max([int(meta.get("last_point") or 0)] + list(last_x.values()))
    all_drops = sorted(drops + list(meta.get("drops") or []), key=lambda d: (-d["E2"], -(d["u16_E1"] - d["u16_E2"])))
    meta2 = {**meta, "coverage": cov2, "hotkeys": hks, "reg": reg, "facts_head": facts_at, "drops": all_drops,
             "last_point": lp, "head": max(int(meta.get("head") or 0), lp), "generated_at": int(now), "refreshed_at": int(now),
             "points": int(meta.get("points") or 0) + done}
    index.swap(meta2, arrays)
    if index.live_root is not None and last_x:
        try:
            _save_index(index.live_root, meta2, arrays)
        except Exception:  # noqa: BLE001 - kept in memory only
            pass
    return {"points_read": done,
            "epochs_added": added, "drops_added": len(drops), "last_point": lp, "behind_head_blocks": max(0, end - lp),
            "requests": getattr(rd, "requests", None), "error": err}


def _save_index(root: Path, meta: dict, arrays: dict):
    import numpy as np
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / "pay.tmp.npz"
    np.savez(tmp, **arrays)
    tmp.replace(root / "pay.npz")
    (root / "meta.tmp.json").write_text(json.dumps(meta, separators=(",", ":")))
    (root / "meta.tmp.json").replace(root / "meta.json")


class IndexRefresher:
    """Keeps the pay index under about an hour behind the chain while the app runs: a pass at start, then every
    REFRESH_EVERY_S, and on a request when the last pass is older than that (a suspended machine wakes on a request).
    Pages say "updating" while a pass runs and always give the index's age."""

    def __init__(self, index: "Index", reader=None):
        self.index = index
        self.reader = reader or ChainReader
        self._rd = None
        self._lock = threading.Lock()
        self._loop = None
        self.state = {"running": False, "started_at": None, "last_try_at": None, "last_ok_at": None, "error": None,
                      "last": None}

    def off(self) -> bool:
        return os.environ.get("YUMA_WHY_OFFLINE") == "1" or os.environ.get("YR_INDEX_REFRESH") == "0"

    def kick(self, force: bool = False) -> bool:
        """Start a pass now if one is due (or force); True when a pass is running after the call."""
        if self.off():
            return False
        with self._lock:
            if self.state["running"]:
                return True
            wait = RETRY_S if self.state["error"] else REFRESH_EVERY_S
            if not force and self.state["last_try_at"] and time.time() - self.state["last_try_at"] < wait:
                return False
            self.state.update(running=True, started_at=time.time(), last_try_at=time.time())
        threading.Thread(target=self._run, daemon=True, name="index-refresh").start()
        return True

    def _run(self):
        try:
            if self._rd is None:
                self._rd = self.reader()
            r = refresh_index(self.index, self._rd)
            self.state.update(last=r, error=r.get("error"))
            if not r.get("error"):
                self.state["last_ok_at"] = time.time()
            print(json.dumps({"index_refresh": r}), flush=True)
        except Exception as e:  # noqa: BLE001 - reported on the pages; the next pass retries
            self._rd = None
            self.state["error"] = f"{type(e).__name__}: {str(e)[:200]}"
            print(json.dumps({"index_refresh_error": self.state["error"]}), flush=True)
        finally:
            self.state["running"] = False

    def start(self):
        """A pass now, then one whenever due (checked every minute) while the machine runs."""
        if self.off() or self._loop is not None:
            return
        def loop():
            while True:
                self.kick()
                time.sleep(60)
        self._loop = threading.Thread(target=loop, daemon=True, name="index-timer")
        self._loop.start()

    def view(self) -> dict:
        m = self.index.meta
        s = self.state
        return {"updating": bool(s["running"]), "auto": not self.off(), "every_s": REFRESH_EVERY_S,
                "last_point": m.get("last_point"), "refreshed_at": m.get("refreshed_at") or m.get("generated_at"),
                "error": s["error"], "last_pass": s["last"]}


INDEX = Index(DATA / "index", whydata.cache_dir() / "index")
REFRESH = IndexRefresher(INDEX)


class IndexedArchive(Archive):
    """The CLI's Archive, with chain Incentive / LastMechansimStepBlock answered from the pay index where it covers
    the block (the index holds those exact stored values), and a hook that reports progress."""

    def __init__(self, *a, progress=None, **kw):
        super().__init__(*a, **kw)
        self.progress = progress or (lambda *_: None)
        self.stats["index"] = 0

    def last_epoch(self, netuid, block):
        v = INDEX.last_epoch(netuid, block)
        if v is not None:
            self.stats["index"] += 1
            return v
        return super().last_epoch(netuid, block)

    def incentive(self, netuid, block):
        v = INDEX.incentive(netuid, block)
        if v is not None:
            self.stats["index"] += 1
            return v
        return super().incentive(netuid, block)

    def prefetch(self, netuid, epochs):
        """Start reading the native dumps of these epoch blocks in parallel (own connection each) while the identity
        checks run, when the index already names the epochs and a runner exists for their runtime."""
        from concurrent.futures import Future
        from . import native as N
        if self.offline:
            return
        todo = {}
        for E in epochs:
            p = self.root / "native" / f"{netuid}_{E}.json.gz"
            spec = N.spec_for_block(E - 1)
            if p.exists() or p in _PREFETCH or spec is None or not N.runner_path(N.tag_for_spec(spec)).exists():
                continue
            todo[E] = p
            _PREFETCH[p] = Future()
        if not todo:
            return
        t0 = [time.time()]

        def done(E, d, err):
            p, fut = todo[E], _PREFETCH.get(todo[E])
            if err is not None or d is None:
                print(json.dumps({"prefetch": f"{netuid}@{E}", "error": str(err)[:200]}), flush=True)
                if fut: fut.set_exception(err or RuntimeError("no dump"))
                return
            tmp = p.with_name(p.name + ".part")
            N.save(d, tmp)
            tmp.rename(p)
            print(json.dumps({"prefetch": f"{netuid}@{E}", "seconds": round(time.time() - t0[0], 1), "rpc_calls": d.get("rpc_calls")}), flush=True)
            t0[0] = time.time()
            if fut: fut.set_result(int(d.get("rpc_calls") or 0))

        def go():  # E2 then E1 on one archive connection
            try:
                N.dump_many(netuid, list(todo), done, log=lambda m: print(json.dumps({"prefetch": netuid, "msg": m[:160]}), flush=True))
            except Exception as ex:  # noqa: BLE001
                for p in todo.values():
                    f = _PREFETCH.get(p)
                    if f and not f.done(): f.set_exception(ex)
        _POOL.submit(go)

    def native_dump(self, netuid, E):
        p = self.root / "native" / f"{netuid}_{E}.json.gz"
        fut = _PREFETCH.get(p)
        if not p.exists():
            self.progress(f"Reading every storage value epoch {E:,} uses from the public archive")
        if fut is not None:
            try:
                self.stats["live"] += fut.result()
                self.stats["cached"] -= 1  # the read below finds the prefetched file; count it once, as live
            except Exception:  # noqa: BLE001 - fall back to the ordinary (retrying) read
                pass
            finally:
                _PREFETCH.pop(p, None)
        return super().native_dump(netuid, E)

    def lean_inputs(self, netuid, E):
        self.progress(f"Reading epoch {E:,} inputs for the python engine (no native runner for this runtime)")
        return super().lean_inputs(netuid, E)


# ============================================================================================ results
def _results_dirs() -> list[Path]:
    rt = whydata.cache_dir() / "results"
    rt.mkdir(parents=True, exist_ok=True)
    return [DATA / "whys", rt]


def _key(n, u, e) -> str:
    return f"{n}_{u}_{e}"



DEFAULT_WINDOW = 7 * 7200       # yumareplay.why.DEFAULT_WINDOW: the CLI's search window without --from
FRESH_BLOCKS = 300              # the index answers "the last ~7 days" alone when it is at most this far behind (~1 h)


def index_age_blocks() -> int | None:
    """How far the index is behind now, in blocks (12 s each), from when its last point was read."""
    t = INDEX.meta.get("refreshed_at") or INDEX.meta.get("generated_at")
    return None if not t else max(0, int((time.time() - float(t)) / 12))


def index_search(n: int, u: int) -> dict | None:
    """`yuma why`'s search without --from/--to (the stored Incentive at every epoch of the last ~7 days, and the drop
    yumareplay.why._falls picks: the newest drop by the one rule, why.DROP_RULE), answered from the pay index alone. None when the index cannot answer it: the subnet is not
    indexed, or the index is more than FRESH_BLOCKS behind."""
    from . import why as W
    s = INDEX.series(n, u)
    age = index_age_blocks()
    if not s or not s["blocks"] or age is None or age > FRESH_BLOCKS:
        return None
    hs = INDEX.meta.get("hotkeys", {}).get(str(n)) or []
    if u >= len(hs) or not hs[u]:
        return None
    to = s["seen_until"]
    frm = to - DEFAULT_WINDOW
    rg = (INDEX.meta.get("reg", {}).get(str(n)) or [])
    reg = int(rg[u]) if u < len(rg) and rg[u] else 0
    if reg and frm < reg:  # the window opens when this hotkey registered (why.identity does the same)
        frm = reg
    baseline = not (reg and frm <= reg)
    if s["blocks"][0] - s["tempo"] > frm:  # an epoch of the window may be older than the index
        return None
    pts = [[b, v, "index"] for b, v in zip(s["blocks"], s["u16"]) if frm < b <= to]
    if baseline:
        i = whydata.series_pos(s["blocks"], s["seen_until"], s["tempo"], frm)
        if i is None:
            return None
        pts.insert(0, [frm, s["u16"][i], "index"])
    falls = W._falls(pts, W.MIN_REL_DROP)
    out = {"from": frm, "to": to, "method": "scan", "which": "Incentive", "probes": [p[:2] for p in pts], "n_probes": len(pts),
           "index_reads": len(pts), "archive_reads": 0, "rule": W.DROP_RULE,
           "falls": falls[:5], "u16_from": pts[0][1] if pts else None, "u16_to": pts[-1][1] if pts else None,
           "hotkey": hs[u], "registered_at": reg or None}
    span = f"blocks {frm:,}..{to:,}: stored incentive read at {len(pts)} epochs from the pay index"
    if falls:
        f = falls[0]
        E2 = f["to_block"]
        i = s["blocks"].index(E2)
        out["drop"] = {"E1": s["blocks"][i - 1] if i else f["from_block"], "E2": E2, "u16_E1": f["u16_from"], "u16_E2": f["u16_to"]}
        out["text"] = W.search_text(span, falls, W.MIN_REL_DROP, E2)
    else:
        out["largest_fall"] = W.largest_fall(pts)
        out["text"] = W.search_text(span, falls, None, None, out["u16_from"], out["u16_to"], pts)
    return out


_HK_SPAN = re.compile(r"has had hotkey (\S+) from block ([\d,]+) to ([\d,]+)\.")
_NO_REVEALS = re.compile(r"checked 0 reveal\(s\) in blocks ([\d,]+)\.\.([\d,]+): each came in commit order")


def normalise(r: dict) -> dict:
    """Verdicts saved before 12 Dec 2026 carry two texts reworded since (the engine now writes the new ones):
    "has had hotkey X from block A to B" (B was only the end of the 1-block window the page asked about) and
    "checked 0 reveal(s) ...: each came in commit order" (nothing was checked)."""
    s = json.dumps(r)
    if "from block" not in s and "checked 0 reveal" not in s:
        return r
    reg = r.get("registered_at")
    def hk(m):
        return (f"has had hotkey {m.group(1)} since it registered at block {reg:,}." if reg
                else f"held hotkey {m.group(1)} through the searched blocks {m.group(2)}..{m.group(3)}.")
    def nr(m):
        return f"no weight commit was revealed in blocks {m.group(1)}..{m.group(2)}, so there is no reveal order to check"
    r = json.loads(s)
    for c in r.get("checks") or []:
        if isinstance(c.get("text"), str):
            c["text"] = _NO_REVEALS.sub(nr, _HK_SPAN.sub(hk, c["text"]))
    def walk(o):
        if isinstance(o, dict):
            return {k: (_NO_REVEALS.sub(nr, v) if isinstance(v, str) else walk(v)) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(x) for x in o]
        return o
    return walk(r)


def _auto_result(n: int, u: int) -> dict | None:
    """A default-window verdict computed on this machine, while it is still about the newest blocks (its window ends
    within FRESH_BLOCKS of the index's last point) and the same hotkey holds the UID."""
    p = _results_dirs()[-1] / f"{n}_{u}_auto.json"
    if not p.exists():
        return None
    r = json.loads(p.read_text())
    to = (r.get("window") or {}).get("to") or (r.get("bisect") or {}).get("to") or 0
    f0 = ((r.get("bisect") or {}).get("falls") or [None])[0]
    if f0 and not f0.get("major"):  # picked by the rule before the one drop rule (a fall smaller than a drop): ask again
        return None
    hk = INDEX.hotkey(n, u)
    if (INDEX.meta.get("last_point") or 0) - to > FRESH_BLOCKS or (hk and r.get("hotkey") and hk != r.get("hotkey")):
        return None
    return r


def role_of(n: int, u: int) -> str | None:
    """"validator" or "miner" for SN n UID u at the chain head (yumareplay.why.role_rule on the head's permit, stake
    weight, dividends and incentive); None when the head does not answer."""
    from . import why as W
    r = HEAD.roles(n)
    if not r:
        return None
    g = lambda k: (r[k][u] or 0) if u < len(r[k]) else 0
    tot = float(sum(r["stake_weight"]))
    return W.role_rule(bool(g("permit")), g("stake_weight") / tot if tot else 0.0, g("dividends"), g("incentive"))


def default_answer(n: int, u: int) -> tuple[dict | None, int | None, dict | None]:
    """What /why/n/u shows without ?e=: (verdict or None, epoch to explain or None, the search that picked it).
    The search is yuma why's default over the last ~7 days (index_search). With the index fresh it is answered at once
    and the verdict of that epoch is served (bundled or computed before) or computed; otherwise a default-window job
    (key "auto") runs the same search with the index for what it covers and the archive for the rest.
    A validator is asked about its dividends, which the pay index does not hold: its answer is always the
    default-window job, which searches the stored dividends at every epoch of the window."""
    def validator():
        r = _auto_result(n, u)
        ok = r is not None and (r.get("role") == "validator" or (r.get("role_facts") or {}).get("routed"))
        return (present(normalise(r)) if ok and not _missed_incentive_drop(r, n, u) else None), None, None
    if role_of(n, u) == "validator":
        return validator()
    s = index_search(n, u)
    if s is not None and s.get("drop"):
        E2 = s["drop"]["E2"]
        r = _load_result(n, u, E2)
        if r is not None and r.get("role") == "validator":  # the incentive search found a validator's self-weight
            return validator()
        return (present(r, s) if r is not None else None), E2, s
    r = _auto_result(n, u)
    return (present(normalise(r)) if r is not None else None), None, s


_BETWEEN_N = re.compile(r"between blocks [\d,]+ and ([\d,]+): (its stored \w+) did not fall by ([\d.]+%) or more from one epoch to "
                        r"the next \([12] epochs? read\)")
_DIV_BETWEEN = re.compile(r"Dividends did not fall by ([\d.]+%) or more from one epoch to the next between blocks [\d,]+ and "
                          r"([\d,]+) \([12] epochs? read\)")
_SPAN = re.compile(r"(?:the searched |searched )?blocks ([\d,]+)\.\.([\d,]+)")
# verdicts written before the one drop rule (why.DROP_RULE) name other thresholds: say them by the one rule
_OLD_RULE = [
    (re.compile(r"; \d+ other falls? of [\d.]+% or more"), lambda W: ""),
    (re.compile(r"(its stored \w+) did not fall by [\d.]+% or more from one epoch to the next"), lambda W: r"no drop in \1 (" + W.DROP_RULE + ")"),
    (re.compile(r"Dividends did not fall by [\d.]+% or more from one epoch to the next"), lambda W: "No drop in its dividends (" + W.DROP_RULE + ")"),
    (re.compile(r"no (?:fall|drop) of [\d.]+% or more(?: from one epoch to the next)?"), lambda W: "no drop (" + W.DROP_RULE + ")"),
    (re.compile(r"the newest fall of more than 30% \(from at least 1,000 u16\)"), lambda W: "the newest drop (" + W.DROP_RULE + ")"),
    (re.compile(r"the largest fall \(none fell more than 30% from at least 1,000 u16\)"),
     lambda W: "the largest fall in the window, smaller than a drop (" + W.DROP_RULE + ")"),
    (re.compile(r"less than a [\d.]+% fall"), lambda W: "not a drop (" + W.DROP_RULE + ")"),
]


def one_rule(s: str) -> str:
    """A stored text in the words of the one drop rule (why.DROP_RULE)."""
    from . import why as W
    if "%" not in s:
        return s
    for rx, rep in _OLD_RULE:
        s = rx.sub(rep(W), s)
    return s
_STAKE = re.compile(r"(\d+(?:\.\d+)?%) of stake([),])")


def _num(s: str) -> int:
    return int(s.replace(",", ""))


def _walk_str(o, f):
    if isinstance(o, str):
        return f(o)
    if isinstance(o, dict):
        return {k: (v if k in ("trace", "series", "probes") else _walk_str(v, f)) for k, v in o.items()}
    if isinstance(o, list):
        return [_walk_str(x, f) for x in o]
    return o


def _window(r: dict):
    q = r.get("query") or {}
    if q.get("epoch") is not None:
        return q["epoch"] - 1, q["epoch"]
    f, t = q.get("from_resolved"), q.get("to_resolved")
    if f is None or t is None:
        b = r.get("bisect") or {}
        f, t = b.get("from"), b.get("to")
    return f, t


def _set_d(checks: list, status: str, text: str) -> list:
    out = [c for c in checks if c.get("code") != "d"]
    at = next((i for i, c in enumerate(checks) if c.get("code") == "d"), None)
    at = len([c for c in checks[:at] if c.get("code") != "d"]) if at is not None else 0
    out.insert(at, {"code": "d", "status": status, "text": text})
    return out


def present(r: dict | None, search: dict | None = None) -> dict | None:
    """One story of how the epoch was found, whatever engine version wrote the verdict.

    - The default search (index_search) picked this epoch: the search is shown everywhere (How the epoch was found,
      the Checks line, the reproduce command over the same blocks).
    - The epoch was given (?e=, --epoch) or the run read only the epoch and the one before it (verdicts saved before
      the engine said so): "epoch pinned by the link", never a one- or two-epoch "search", and the reproduce command
      is `--epoch E`.
    Also labels every stake share by what it is: active stake in the proof (the epoch's own stake, run_epoch.rs), stake
    weight in the first read (StakeWeight as stored), and adds the plain-words "why it takes N" to a multi-input set."""
    from . import why as W
    if not r or not isinstance(r, dict) or r.get("schema") is None and r.get("netuid") is None:
        return r
    r = _walk_str(dict(r), one_rule)
    n, who = r.get("netuid"), (r.get("query") or {}).get("who", r.get("uid"))
    base = f"yuma why {who} --netuid {n}"
    E = r.get("epochs") or {}
    checks = [dict(c) for c in r.get("checks") or []]
    val = r.get("role") == "validator"
    if val and (r.get("search") or {}).get("which") == "Incentive":
        r.pop("search")   # an incentive search says nothing about a validator's dividends
    if search is not None and search.get("drop") and E.get("E2") and search["drop"]["E2"] == E["E2"] and not val:
        r["search"] = search
        r["bisect"] = dict(search)
        checks = _set_d(checks, "info", search.get("text") or "")
        r["reproduce"] = f"{base} --from {search['from']} --to {search['to']}"
    else:
        f, t = _window(r)
        b = dict(r.get("bisect") or {})
        if b.get("method") == "pinned":
            r.pop("search", None)
            t = b.get("pinned") or t
            r["reproduce"] = f"{base} --epoch {t}"
        elif f is not None and t is not None and 0 < t - f <= 2:
            which = b.get("which") or ("Dividends" if val else "Incentive")
            what = "dividends" if which == "Dividends" else "incentive"
            pay = r.get("pay") or {}
            a, z = b.get("u16_from"), b.get("u16_to")
            if a is None or z is None:
                a, z = (pay.get("E1") or {}).get("chain_u16"), (pay.get("E2") or {}).get("chain_u16")
            E1 = E.get("E1") or (b.get("drop") or {}).get("E1")
            rel = W.VAL_MIN_DROP if which == "Dividends" else W.MIN_REL_DROP
            if a is not None and z is not None:
                text = W.pin_text(E1, t, a, z, what, "link", rel)
                probes = [[E1 or t - 1, a], [t, z]]
            else:
                text = (f"Epoch {t:,} {W.PIN_WORDS['link']}. No search was run; without ?e= the page searches the last ~7 days "
                        f"for the newest drop.")
                probes = []
            fell = bool(E.get("E1")) and a is not None and z is not None and W.pin_fell(a, z)
            r["bisect"] = {**{k: v for k, v in b.items() if k not in ("probes", "text", "falls")}, "from": E1 or t - 1, "to": t,
                           "method": "pinned", "pinned": t, "pin_source": "link", "which": which, "u16_from": a, "u16_to": z,
                           "probes": probes, "n_probes": len(probes), "text": text}
            r.pop("search", None)
            checks = _set_d(checks, "info" if fell else "pass", text)
            r["reproduce"] = f"{base} --epoch {t}"

            def pin_words(s: str) -> str:
                s = _BETWEEN_N.sub(lambda m: f"at the pinned epoch {m.group(1)}: no drop in {m.group(2)} from the epoch before "
                                   f"({W.DROP_RULE})", s)
                s = _DIV_BETWEEN.sub(lambda m: f"At the pinned epoch {m.group(2)}: no drop in its stored dividends from the epoch "
                                     f"before ({W.DROP_RULE})", s)
                return _SPAN.sub(lambda m: (f"the pinned epoch {m.group(2)}" if 0 <= _num(m.group(2)) - _num(m.group(1)) <= 2
                                            else m.group(0)), s)
            r = _walk_str(r, pin_words)
            checks = _walk_str(checks, pin_words)
    r["checks"] = [{**c, "text": _STAKE.sub(r"\1 of active stake\2", c["text"])} if isinstance(c.get("text"), str) else c
                   for c in checks]
    v = r.get("verdict")
    if isinstance(v, dict):
        v = dict(v)
        if isinstance(v.get("text"), str):
            v["text"] = plain_text(_STAKE.sub(r"\1 of active stake\2", v["text"]), r)
        if str(v.get("class", "")).endswith("_set") or v.get("class") == "mixed":  # always in today's words
            wt = W.together_text(r)
            if wt:
                v["why_together"] = wt
            sm = W.set_members(r)
            if sm:
                v["set_members"] = sm
        td = W.what_to_do({**r, "verdict": v})
        if td:
            v["what_you_can_do"] = td
        r["verdict"] = v
    pa = pay_alpha(r)
    if pa:
        r["pay_alpha"] = pa
    fr = r.get("first_read")
    if isinstance(fr, dict):
        fr = dict(fr)
        fr["lines"] = [_STAKE.sub(r"\1 of stake weight\2", x) if isinstance(x, str) else x for x in fr.get("lines") or []]
        fr.setdefault("stake_note", W.STAKE_NOTE)
        r["first_read"] = fr
    return r



BLOCKS_PER_DAY = 7200   # 12 s blocks


def plain_text(t: str, r: dict) -> str:
    """A stored verdict text in today's words: a best single input or one input alone that restores nothing is said so
    (never "restores 0.0%"), and a single-cause share that rounds to 100% names its rao gap to the pay before the drop."""
    from . import why as W
    t = t.replace("the best one alone restores 0.0%", "no single change brings any of it back").replace("(alone 0.0%)", "(alone nothing)")
    s0 = (r.get("singles") or [None])[0] or {}
    p1 = ((r.get("pay") or {}).get("E1") or {})
    E1 = (r.get("epochs") or {}).get("E1")
    for a in r.get("attribution") or []:   # a reveal in the epoch's own block, placed by the block's event order
        for o in (a.get("epoch_order"), (a.get("moved_at") or {}).get("epoch_order")):
            if not o or not o.get("block"):
                continue
            words, at = W.same_block_words(o), f"revealed weights at block {W._fmt(o['block'])}"
            if words in t or at not in t:
                continue
            t = t.replace(at + " (", f"{at} ({words}; ", 1) if at + " (" in t else t.replace(at, f"{at} ({words})", 1)
    gap = W.rao_gap(s0.get("rao"), p1.get("chain_rao"), s0.get("restored"), E1)
    if gap and s0.get("rao") is not None and "within the same u16" not in t:
        t = t.replace(f"{W._fmt(s0['rao'])} rao).", f"{W._fmt(s0['rao'])} rao{gap}).", 1)
    return t


def pay_alpha(r: dict) -> dict | None:
    """A miner's pay in alpha, when the chain gives it exactly: the incentive emission the chain paid the UID at E1 and
    at E2 (rao, from the epoch's emission events; 1 alpha = 10^9 rao), and per day at that rate: one epoch every
    E2 - E1 blocks (the subnet's epoch spacing in the pay index must agree), 7,200 blocks a day. None otherwise."""
    p, E = r.get("pay") or {}, r.get("epochs") or {}
    if p.get("metric") == "dividends" or not p.get("E1") or not p.get("E2"):
        return None
    a, b, E1, E2 = p["E1"].get("chain_rao"), p["E2"].get("chain_rao"), E.get("E1"), E.get("E2")
    if a is None or b is None or not E1 or not E2:
        return None
    gap = E2 - E1
    t = (INDEX.meta.get("tempo") or {}).get(str(r.get("netuid")))
    if not gap or (t is not None and int(t) != gap):
        return None
    per_day = BLOCKS_PER_DAY / gap
    return {"E1_alpha_per_epoch": a / 1e9, "E2_alpha_per_epoch": b / 1e9, "blocks_per_epoch": gap, "epochs_per_day": per_day,
            "E1_alpha_per_day": a / 1e9 * per_day, "E2_alpha_per_day": b / 1e9 * per_day,
            "source": "the incentive emission the chain paid this UID at each epoch (rao, 10^9 per alpha)",
            "per_day": f"x {BLOCKS_PER_DAY:,} blocks a day / {gap} blocks per epoch"}


def find_result(n: int, u: int, e: int | None) -> dict | None:
    """The verdict for epoch e (bundled, or computed here before); e None: the default answer (default_answer)."""
    if e is None:
        return default_answer(n, u)[0]
    return present(_load_result(n, u, e))


def _load_result(n: int, u: int, e: int) -> dict | None:
    """The saved verdict for epoch e as stored (normalised, not yet presented), None when there is none or it is stale."""
    for d in _results_dirs():
        p = d / f"{_key(n, u, e)}.json"
        if p.exists():
            r = json.loads(p.read_text())
            if not _stale_miner_answer(r) and not _missed_incentive_drop(r, n, u):
                return normalise(r)
    return None


VALIDATOR_NO_DROP = ("validator_steady", "validator_no_dividends")


def _missed_incentive_drop(r: dict, n: int, u: int) -> bool:
    """A validator answer saved before incentive drops were routed (why.Why.route_validator): it found no dividends
    drop, yet the pay index lists an incentive drop of this UID inside its window. Such an answer is about the wrong
    thing (the list row is an incentive drop), so it is asked again and the engine now explains the incentive drop."""
    if r.get("role") != "validator" or (r.get("verdict") or {}).get("class") not in VALIDATOR_NO_DROP:
        return False
    E2 = (r.get("epochs") or {}).get("E2")
    q = r.get("query") or {}
    lo = q.get("from_effective") or q.get("from_resolved") or ((E2 or 0) - 1)
    hi = q.get("to_resolved") or E2 or 0
    if q.get("epoch") is not None or (r.get("bisect") or {}).get("method") == "pinned":
        lo, hi = (E2 or 0) - 1, E2 or 0
    return any(lo < d["E2"] <= hi for d in INDEX.drops_for(n, u))


def _stale_miner_answer(r: dict) -> bool:
    """A verdict that asked the miner question of a UID that is itself a staked validator: from before validator UIDs
    were asked about their dividends (no role: it listed itself among the validators), or from before a permitted UID
    with material stake counted as a validator whatever its self-weight brings it (role "miner", yet it holds
    MATERIAL_STAKE or more of active stake itself)."""
    from . import why as W
    if r.get("role") == "validator" or (r.get("query") or {}).get("role") or (r.get("role_facts") or {}).get("routed"):
        return False
    tv = (r.get("who_weights") or {}).get("top_validators") or []
    least = W.MATERIAL_STAKE if r.get("role") == "miner" else 0.0
    return any(t.get("uid") == r.get("uid") and (t.get("stake_share") or 0) > least for t in tv)


def save_result(res: dict, n: int, u: int, e_req: int | None):
    rt = _results_dirs()[-1]
    E2 = (res.get("epochs") or {}).get("E2")
    body = json.dumps(res, default=str)
    for e in {E2, e_req} - {None}:
        (rt / f"{_key(n, u, e)}.json").write_text(body)
    if e_req is None:  # the default window: kept as the UID's newest answer (_auto_result)
        (rt / f"{_key(n, u, 'auto')}.json").write_text(body)


# ============================================================================================ jobs
JOBS: dict[str, dict] = {}
BY_KEY: dict[str, str] = {}
Q: "queue.Queue[str]" = queue.Queue()
DURATIONS: "collections.deque[float]" = collections.deque(maxlen=20)   # seconds the last jobs took, for the wait estimate
TYPICAL_JOB_S = 40.0   # before any job ran here: a replay with its archive reads usually takes 20-60 s
_worker = None
_wlock = threading.Lock()


def _push(job, text):
    job["steps"].append({"t": round(time.time() - job["started"], 1), "text": text})


def _run_job(job, arch):
    from . import why as W
    n, u, e = job["netuid"], job["uid"], job["e"]
    push = lambda t: _push(job, t)
    arch.progress = push

    class WebWhy(W.Why):
        def identity(self):
            push("Checking the UID: registered, same hotkey, immunity")
            return super().identity()

        def bisect(self, uid, frm, to, *a, **kw):
            what = "dividends" if kw.get("which") == "Dividends" else "pay"
            if self.pin is not None:  # no search: the pinned epoch and the one before it (Why.pinned)
                try:
                    E = self.arch.last_epoch(self.netuid, to)
                except Exception:  # noqa: BLE001 - the step line only; pinned() reads it again and reports a failure
                    E = None
                if job.get("search") and E:  # the default search picked the epoch from the pay index
                    push(f"The pay index puts the newest drop at epoch {E:,}: reading the stored {what} there and at the "
                         f"epoch before")
                else:
                    push(f"Epoch pinned: reading the stored {what} at epoch {E:,} and the one before" if E else
                         f"Epoch pinned: reading the stored {what} at the pinned epoch and the one before")
            else:
                push(f"Reading the stored {what} at every epoch of blocks {frm:,} to {to:,}, to find where it dropped")
            return super().bisect(uid, frm, to, *a, **kw)

        def detect_role(self, uid, frm, to):
            r = super().detect_role(uid, frm, to)
            if r == "validator":
                push("This UID holds a validator permit: checking whether its dividends or its incentive dropped")
            return r

        def route_validator(self, uid, frm, to, E_to):
            out = super().route_validator(uid, frm, to, E_to)
            # the step says the route actually taken, after both searches
            if (self.res.get("role_facts") or {}).get("routed"):
                push("Its dividends did not drop and its incentive did: explaining the incentive drop")
            elif self.res.get("role") == "validator":
                push("Explaining its dividends, the pay a validator earns")
            return out

        def engine_for(self, E):
            r = super().engine_for(E)
            push(f"Replaying epoch {E:,} in " + (f"subtensor {r[2]} (native Rust epoch)" if r[0] == "native" else "the python port"))
            return r

        def drop(self, eng, uid, E1, E2, v1, v2):
            push("Undoing each changed input alone, then the smallest set that brings the "
                 + ("dividends" if self.res.get("role") == "validator" else "pay") + " back")
            return super().drop(eng, uid, E1, E2, v1, v2)

    orig = W.attribute_row

    def attribute_row(arch_, netuid, v, hk, uid, E1, E2, cr):
        push(f"Finding the {'reveal' if cr else 'set_weights'} block of validator UID {v} in storage and events")
        return orig(arch_, netuid, v, hk, uid, E1, E2, cr)
    W.attribute_row = attribute_row
    try:
        frm, to = window_for(n, u, e)
        pin = e if e is not None and frm is None else None
        if e is not None:  # the index names both epochs already: start their dumps now, beside the identity checks
            E2 = INDEX.last_epoch(n, e)
            E1 = INDEX.last_epoch(n, E2 - 1) if E2 else None
            arch.prefetch(n, [x for x in (E2, E1) if x])
        def on_first(f):
            job["first"] = f
            push(f"First read ready ({f['elapsed_s']:.1f} s); proof running")
        res = WebWhy(n, str(u), frm, to, "auto", arch, on_first=on_first, pin=pin, pin_source="link").run()
    finally:
        W.attribute_row = orig
    return res


def window_for(n: int, u: int, e: int | None):
    """Blocks the engine searches: (None, None), the CLI's default (the last ~7 days to the head). With an epoch E
    there is no search: the job pins E (yuma why --epoch E reads E and the epoch before it)."""
    return None, None


def _worker_loop():
    import bittensor  # noqa: F401 - import before a prefetch thread does: two threads importing it at once deadlock
    arch = IndexedArchive()  # the worker's own archive: one connection, one disk cache (sqlite stays in this thread)
    try:
        arch.st  # open the archive connection before the first question  # noqa: B018
    except Exception:  # noqa: BLE001 - offline, or the archive is down: the first job retries
        pass
    last_done = time.time()
    while True:
        jid = Q.get()
        job = JOBS[jid]
        if time.time() - last_done > 45:  # an idle (or suspended) machine's socket is usually dead: reconnect first
            arch._st = None
        job.update(status="running", started=time.time())
        arch.stats = {"live": 0, "cached": 0, "refusals": 0, "retries": 0, "index": 0}
        try:
            res = _run_job(job, arch)
            res.setdefault("timings", {})["server_wall_s"] = round(time.time() - job["started"], 2)
            save_result(res, job["netuid"], job["uid"], job["e"])
            DURATIONS.append(time.time() - job["started"])
            # the default search that picked this epoch is shown, not saved: it moves with the index
            job.update(status="done", result=holder_note(present(res, job.get("search"))))   # the note is read at the head
            _push(job, "Done")
        except BaseException as ex:  # noqa: BLE001 - a failed job reports, the worker lives on
            job.update(status="error", error=f"{type(ex).__name__}: {str(ex)[:300]}")
        finally:
            job["finished"] = last_done = time.time()
            BY_KEY.pop(job["key"], None)


def _ensure_worker():
    global _worker
    with _wlock:
        if _worker is None:
            _worker = threading.Thread(target=_worker_loop, daemon=True)
            _worker.start()


def submit(n: int, u: int, e: int | None, search: dict | None = None) -> dict:
    _ensure_worker()
    with _wlock:
        k = _key(n, u, e)
        if k in BY_KEY and JOBS[BY_KEY[k]]["status"] in ("queued", "running"):
            return JOBS[BY_KEY[k]]
        jid = uuid.uuid4().hex[:12]
        job = {"id": jid, "key": k, "netuid": n, "uid": u, "e": e, "status": "queued", "steps": [], "queued_at": time.time(),
               "started": time.time(), "search": search}
        JOBS[jid] = job
        BY_KEY[k] = jid
        Q.put(jid)
        return job


def wait_estimate(ahead: list[dict]) -> int:
    """Seconds until a queued job starts: what the running job has left and a typical job for each one queued before
    it, a typical job being the median of the last ones here. Jobs run one at a time: the machine has 512 MB, and a
    replay's native dumps and archive reads use most of it."""
    ds = sorted(DURATIONS)
    typ = ds[len(ds) // 2] if ds else TYPICAL_JOB_S
    now = time.time()
    left = sum(max(5.0, typ - (now - j["started"])) if j["status"] == "running" else typ for j in ahead)
    return int(round(left))


def _job_view(job: dict) -> dict:
    out = {k: job[k] for k in ("id", "netuid", "uid", "e", "status", "steps", "first") if k in job}
    if job["status"] == "queued":
        ahead = [j for j in JOBS.values() if j["status"] in ("queued", "running") and j["queued_at"] < job["queued_at"]]
        out["ahead"] = len(ahead)
        out["wait_s"] = wait_estimate(ahead)
    out["elapsed_s"] = round((job.get("finished") or time.time()) - job["started"], 1)
    if job["status"] == "done":
        out["result"] = job["result"]
    if job["status"] == "error":
        out["error"] = job["error"]
    return out


# ============================================================================================ helpers
def _engines() -> list[str]:
    from . import native as N
    d = N.BIN_DIR
    return sorted(p.parent.name for p in d.glob("*/replay-runner")) if d.exists() else []


def _check_uid(n: int, u: int):
    if n == 0:
        raise HTTPException(404, whyask.ROOT_MSG)
    k = INDEX.n_uids(n)
    if k is None or not 0 <= u < k:  # the index is a snapshot: a subnet or UID added since is checked at the chain head
        h = HEAD.uid_holder(n, u)
        if h is not None:
            if not h["exists"]:
                raise HTTPException(404, f"Subnet {n} does not exist at the chain head (block {h['head']:,}).")
            k = h["n"]
    if k is None and INDEX.ok():
        raise HTTPException(404, f"Subnet {n} is not an active subnet in the index (head block {INDEX.meta.get('head', 0):,}).")
    if k is not None and not 0 <= u < k:
        raise HTTPException(404, f"SN{n} has UIDs 0-{k - 1}; UID {u} does not exist.")


def holder_note(res: dict) -> dict:
    """The verdict plus "holder_change" when another hotkey holds this UID at the chain head than the one the verdict
    is about (the UID was deregistered and re-registered after the drop): the drop is the previous holder's."""
    n, u, hk = res.get("netuid"), res.get("uid"), res.get("hotkey")
    if n is None or u is None or not hk:
        return res
    try:
        h = HEAD.uid_holder(int(n), int(u))
    except (TypeError, ValueError):
        return res
    if not h or not h.get("hotkey") or h["hotkey"] == hk:
        return res
    since = h.get("registered_at")
    text = (f"UID {u} on SN{n} has been held by {h['hotkey']} since block {since:,}; the drop below was the previous "
            f"holder's ({hk}).") if since else f"UID {u} on SN{n} is now held by {h['hotkey']}; the drop below was the previous holder's ({hk})."
    return {**res, "holder_change": {"hotkey": h["hotkey"], "since": since, "previous": hk, "head": h["head"], "text": text}}


def _pct(x) -> str:
    """A share as the page writes it (why.js pct): one decimal, a trailing .0 dropped, so 0.996 is 99.6% here as in the
    verdict and only 0.9995 or more reads 100%."""
    return f"{max(0.0, float(x or 0)) * 100:.1f}".removesuffix(".0") + "%"


def brings_back(x) -> str:
    """"brings back 87.8%" for a list row, in plain words at the ends: over 100% is "brings it all back (and more:
    201.6%)", nothing is "brings none of it back" (the verdict page keeps the exact number with its legend)."""
    x = x or 0
    if x >= 1.0005:
        return f"brings it all back (and more: {_pct(x)})"
    if x < 0.0005:
        return "brings none of it back"
    return f"brings back {_pct(x)}"


def kappa_words(r: dict) -> str | None:
    """"57% -> 6% of stake weighted it; kappa is 50%": the plain words for a set of validators whose stake fell
    below kappa (why.together_text's kappa case), None for any other set."""
    from . import why as W
    wt = (r.get("verdict") or {}).get("why_together") or W.together_text(r) or ""
    if "fell below kappa" not in wt:
        return None
    ww, uid = r.get("who_weights") or {}, r.get("uid")
    e1, e2, k = W.stake_weighting_E1(r), ww.get("stake_weighting_uid"), ww.get("kappa")
    if e1 is None or e2 is None or k is None:
        return None
    return f"{_pct(e1)} → {_pct(e2)} of active stake weighted UID {uid}; kappa is {_pct(k)}"


def short_line(r: dict) -> str:
    """One plain sentence for a list row, from the verdict's structured fields (the verdict text is the long form)."""
    from . import why as W
    v = r.get("verdict") or {}
    c, s0, ms = v.get("class"), (r.get("singles") or [None])[0], r.get("minimal_set") or {}
    if (r.get("role_facts") or {}).get("routed") and c == "self_weight":
        return f"Its incentive was self-weight (it holds a validator permit); undoing its own row {brings_back(s0.get('restored') if s0 else 0)}."
    if c in ("validator_weights", "activity_cutoff", "ghost_commit") and s0 and s0.get("input", [None])[0] == "row":
        share = s0.get("stake_share_E2") if s0.get("stake_share_E2") is not None else s0.get("stake_share_E1")
        return (f"Validator UID {s0['input'][1]} ({_pct(share)} of active stake) changed its weights; "
                f"undoing that alone {brings_back(s0.get('restored'))}.")
    if c == "validator_weights_set" and ms.get("steps"):
        kw = kappa_words(r)
        sm = W.set_members(r)
        if kw and sm:
            return f"{kw}. Undoing {sm} lifts it back over."
        ids = [f"UID {s['input'][1]}" if s["input"][0] in ("row", "stake") else str(s["input"][1]) for s in ms["steps"]]
        names = sm or (ids[0] if len(ids) == 1 else ", ".join(ids[:-1]) + " and " + ids[-1])
        how = "both" if len(ids) == 2 and "any one of" not in names else "them" if "any one of" in names else f"all {len(ids)}"
        return f"Validators {names} changed their weights together; undoing {how} {brings_back(ms.get('restored'))}."
    if c == "nobody_weights_you":
        return "No validator puts weight on this UID."
    if c and c.startswith("validator_dividends") or c in ("validator_steady", "validator_no_dividends"):
        t = v.get("text") or ""
        return t if len(t) <= 150 else t[:147].rsplit(" ", 1)[0] + "…"
    if c == "unexplained":
        return f"No tested input explains it: the best set of changes {brings_back(ms.get('restored'))}."
    t = re.sub(r"\s*\(commit[^)]*\)", "", v.get("text") or "")
    t = re.sub(r"\s*\([\d,]+ -> [\d,]+ u16 \([^)]*\)\)", "", t).replace(" -> ", " → ")
    return t if len(t) <= 150 else t[:147].rsplit(" ", 1)[0] + "…"


def _drop_view(d: dict) -> dict:
    r = find_result(d["netuid"], d["uid"], d["E2"])
    out = {**d, "has_verdict": r is not None}
    if r is not None and r.get("verdict"):
        out["verdict_class"] = r["verdict"]["class"]
        out["verdict_short"] = short_line(r)
    return out


# ============================================================================================ API
def _match_view(n: int, u: int, hk: str | None = None) -> dict:
    ds = sorted(INDEX.drops_for(n, u), key=lambda d: -d["E2"])
    return {"netuid": n, "uid": u, "hotkey": hk or INDEX.hotkey(n, u), "drops": [_drop_view(d) for d in ds[:5]]}


@router.get("/api/lookup")
def api_lookup(q: str = Query(""), netuid: int | None = Query(None, ge=0, le=4096)):
    """Resolve the front door's input as typed: a hotkey (UIDs it holds at the chain head, and the ones it lost since
    the index was read), a coldkey (its hotkeys and their UIDs), or a subnet and UID in any common spelling, links
    included (yumareplay.whyask). "go" is the page to open when the answer is one UID."""
    REFRESH.kick()
    q = q.strip()
    if re.fullmatch(r"\d{1,5}", q) and netuid is not None:
        _check_uid(netuid, int(q))
        return {"matches": [_match_view(netuid, int(q))], "index_head": INDEX.meta.get("head"), "go": f"/why/{netuid}/{q}"}
    try:
        a = whyask.parse(q)
    except whyask.AskError as e:
        raise HTTPException(400, str(e)) from None
    if a["kind"] == "uid":
        return _lookup_uid(a["netuid"], a["uid"], a.get("block"))
    return _lookup_key(a["address"], netuid)


def _lookup_uid(n: int, u: int, block: int | None) -> dict:
    _check_uid(n, u)
    go = f"/why/{n}/{u}"
    if block is not None:
        m = INDEX.meta
        lo, hi = m.get("first_point"), m.get("head")
        if lo and block < lo:
            raise HTTPException(400, f"Block {block:,} is older than the pay index this tool reads (blocks {lo:,} to {hi:,}, the "
                                     f"last 14 days), so it cannot find that drop. Leave the block out for SN{n} UID {u}'s newest drop: \"SN{n} {u}\".")
        E = INDEX.last_epoch(n, block) if hi and block <= hi else None
        go += f"?e={E or block}"
    return {"matches": [_match_view(n, u)], "index_head": INDEX.meta.get("head"), "go": go}


def _label_roles(matches: list[dict]):
    """Each match's role at the head ("validator" / "miner", why.role_rule), and for a validator with no drop listed
    the plain reason: the pay index holds incentive only, so its dividends were not searched."""
    from . import why as W
    rs = HEAD.roles_many([m["netuid"] for m in matches]) if matches else None
    for m in matches:
        r = (rs or {}).get(m["netuid"])
        if not r:
            continue
        u = m["uid"]
        g = lambda k: (r[k][u] or 0) if r.get(k) and u < len(r[k]) else 0
        tot = float(sum(r.get("stake_weight") or [])) or 0.0
        m["role"] = W.role_rule(bool(g("permit")), g("stake_weight") / tot if tot else 0.0, g("dividends"), g("incentive"))
        if not m["drops"]:
            m["no_drop_text"] = ("no incentive drop (dividends not indexed: open the subnet to check)" if m["role"] == "validator"
                                 else "no incentive drop in the last 14 days")


def _lookup_key(addr: str, netuid: int | None) -> dict:
    live = HEAD.hotkey_uids(addr)
    idx = [m for m in INDEX.by_hotkey(addr) if netuid is None or m[0] == netuid]
    base = {"index_head": INDEX.meta.get("head")}
    if live is None:  # the chain did not answer: the pay index, and say how old it is
        if not idx:
            raise HTTPException(404, f"That hotkey holds no UID {'on SN%d ' % netuid if netuid is not None else ''}at the index head "
                                     f"(block {INDEX.meta.get('head', 0):,}). If it was deregistered, type its old UID and subnet.")
        ms = [_match_view(n, u) for n, u in idx]
        for m in ms:
            if not m["drops"]:
                m["no_drop_text"] = "no incentive drop in the index (dividends are not indexed: open it to check)"
        return {**base, "source": "index", "matches": ms}
    head = live["head"]
    cur = [(n, u) for n, u, _ in live["uids"] if n != 0 and (netuid is None or n == netuid)]
    former = []
    for n, u in idx:
        if (n, u) in cur:
            continue
        h = HEAD.uid_holder(n, u) or {}
        nh, since = h.get("hotkey"), h.get("registered_at")
        text = (f"No longer holds SN{n} UID {u}: held by {nh} since block {since:,}; its drops there are the old ones." if nh and since
                else f"No longer holds SN{n} UID {u} (deregistered).")
        former.append({"netuid": n, "uid": u, "hotkey": nh, "since": since, "text": text})
    out = {**base, "source": "chain", "head": head, "matches": [_match_view(n, u, addr) for n, u in cur], "former": former}
    if cur:
        _label_roles(out["matches"])
        return out
    if former:
        out["message"] = (f"{whyask.short(addr)} holds no UID at the chain head (block {head:,}): it was deregistered. "
                          + " ".join(f["text"] for f in former) + " Open one to see the drop explained.")
        return out
    ck = HEAD.coldkey(addr)
    if ck and ck["hotkeys"]:
        rows = [{"hotkey": h["hotkey"], "netuid": n, "uid": u} for h in ck["hotkeys"] for n, u, _ in h["uids"] if n != 0]
        bare = sum(1 for h in ck["hotkeys"] if not any(n != 0 for n, _, _ in h["uids"]))
        k = len(ck["hotkeys"])
        msg = (f"This is a coldkey, not a hotkey: it holds no UID itself. It owns {k} hotkey{'s' if k != 1 else ''}"
               + (f", holding {len(rows)} UID{'s' if len(rows) != 1 else ''} at block {head:,}" if rows else "")
               + (f" ({bare} hold no UID)" if bare and rows else ", none holding a UID" if not rows else "")
               + (". Pick one:" if rows else "."))
        out.update(coldkey={"address": addr, "hotkeys": ck["hotkeys"], "uids": rows}, message=msg)
        return out
    if any(n == 0 for n, _, _ in live["uids"]):
        raise HTTPException(404, "That hotkey holds only a root (SN0) seat. " + whyask.ROOT_MSG)
    raise HTTPException(404, f"That address holds no UID {'on SN%d ' % netuid if netuid is not None else ''}at the chain head "
                             f"(block {head:,}) and owns no hotkeys. If it was deregistered before block {INDEX.meta.get('first_point', 0):,}, "
                             "it has no drop this tool can explain; if later, type its old subnet and UID, e.g. \"SN34 86\".")


def _answer(n: int, u: int, e: int | None):
    """(verdict or None, epoch the job would explain, the default search) for /api/why with or without ?e=."""
    if e is not None:
        return find_result(n, u, e), e, None
    return default_answer(n, u)


def with_link(out: dict, base: str) -> dict:
    """Fill the verdict's "link" (stored as "{base_url}/why/n/u?e=E") with this site's address as the visitor reaches
    it, in a result or a job view that carries one."""
    for k in ("result",):
        r = out.get(k)
        if isinstance(r, dict) and isinstance(r.get("link"), str) and "{base_url}" in r["link"]:
            out = {**out, k: {**r, "link": r["link"].replace("{base_url}", base)}}
    j = out.get("job")
    if isinstance(j, dict):
        out = {**out, "job": with_link(j, base)}
    return out


@router.get("/api/why/{netuid}/{uid}")
def api_why(request: Request, netuid: int, uid: int, e: int | None = Query(None, ge=1)):
    """The verdict when one is ready (status "done": bundled, or computed on this machine before); "running" with the
    job when one is under way; else status "none" with the POST address that starts it (nothing is computed by a GET).
    Without ?e= the answer is about the newest blocks: yuma why's default search over the last ~7 days (index_search).
    The UID's stored pay series is at /api/series/{netuid}/{uid}."""
    if netuid == 0:
        raise HTTPException(404, whyask.ROOT_MSG)
    REFRESH.kick()
    r, target, s = _answer(netuid, uid, e)
    base = {"index": REFRESH.view()}
    if s is not None and r is not None:
        base["search"] = s
    site = public_base(request)
    if r is not None:
        return with_link({**base, "status": "done", "result": holder_note(r)}, site)
    _check_uid(netuid, uid)
    k = _key(netuid, uid, target)
    if k in BY_KEY:
        return with_link({**base, "status": "running", "job": _job_view(JOBS[BY_KEY[k]])}, site)
    q = f"?e={e}" if e is not None else ""
    post = f"{site}/api/why/{netuid}/{uid}{q}"
    return {"status": "none", "netuid": netuid, "uid": uid, "e": e, "target": target, "post": post,
            "message": (f"No verdict is stored for SN{netuid} UID {uid}" + (f" at epoch {e:,}" if e is not None else "")
                        + f". POST {post} to start one (about a minute), then poll /api/job/{{id}} with the id it returns. "
                          f"Opening {site}/why/{netuid}/{uid}{q} does the same.")}


@router.post("/api/why/{netuid}/{uid}")
def api_why_run(request: Request, netuid: int, uid: int, e: int | None = Query(None, ge=1)):
    """Start (or join) a server-side `yuma why` job for this UID; poll /api/job/{id}. Without ?e=: the epoch the default
    search picks (index_search) when the index is fresh, else a job over the whole default window."""
    r, target, s = _answer(netuid, uid, e)
    site = public_base(request)
    if r is not None:  # answered already (bundled or earlier on this machine): no new archive reads
        return with_link({"id": None, "netuid": netuid, "uid": uid, "e": e, "status": "done", "steps": [], "elapsed_s": 0.0,
                          "result": holder_note(r)}, site)
    _check_uid(netuid, uid)
    return with_link(_job_view(submit(netuid, uid, target, search=s)), site)


@router.get("/api/job/{jid}")
def api_job(request: Request, jid: str):
    j = JOBS.get(jid)
    if j is None:
        raise HTTPException(404, "No such job on this machine (jobs live in memory; start it again from the page).")
    return with_link(_job_view(j), public_base(request))


def public_base(request: Request) -> str:
    """The page's own address as the visitor sees it: behind Fly's proxy the app is reached over plain http, so the
    scheme comes from X-Forwarded-Proto (https on the public address)."""
    base = str(request.base_url).rstrip("/")
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip()
    if proto in ("http", "https"):
        base = re.sub(r"^https?://", proto + "://", base)
    elif not re.match(r"^https?://(localhost|127\.|testserver)", base):
        base = re.sub(r"^http://", "https://", base)
    return base


@router.get("/api/why/{netuid}/{uid}/issue.md", response_class=PlainTextResponse)
def api_issue(request: Request, netuid: int, uid: int, e: int | None = Query(None, ge=1)):
    """The verdict as GitHub issue markdown (the CLI's --md), linking back to this page."""
    from . import verdict as V
    r = _answer(netuid, uid, e)[0]
    if r is None:
        raise HTTPException(404, "No verdict yet for this UID; open its page to run one.")
    return V.to_markdown(r, public_base(request))


def _drop_rule() -> str:
    from . import why as W
    return W.DROP_RULE


@router.get("/api/drops")
def api_drops(limit: int = Query(100, ge=1, le=1000), netuid: int | None = Query(None, ge=0, le=4096)):
    """Recent real pay drops on finney found by the index scan, newest first, with whether a verdict is ready."""
    REFRESH.kick()
    m = INDEX.meta
    ds = [d for d in m.get("drops", []) if netuid is None or d["netuid"] == netuid]
    return {"head": m.get("head"), "generated_at": m.get("refreshed_at") or m.get("generated_at"), "first_point": m.get("first_point"),
            "last_point": m.get("last_point"), "subnets": m.get("subnets"), "rule": _drop_rule(), "total": len(ds),
            "index": REFRESH.view(), "drops": [_drop_view(d) for d in ds[:limit]]}


@router.get("/api/series/{netuid}/{uid}")
def api_series(netuid: int, uid: int):
    """One UID's stored Incentive at every indexed epoch ({blocks, u16, seen_until, tempo}): what `yuma why` reads
    instead of one archive request per epoch (it then reads the drop it picks from the archive again)."""
    s = INDEX.series(netuid, uid)
    if s is None:
        raise HTTPException(404, f"SN{netuid} UID {uid} is not in the pay index.")
    m = INDEX.meta
    return {**s, "netuid": netuid, "uid": uid, "first_point": m.get("first_point"), "last_point": m.get("last_point"),
            "refreshed_at": m.get("refreshed_at") or m.get("generated_at")}


@router.get("/api/engines")
def api_engines():
    """Native runners in this image (subtensor's own epoch per runtime tag) and the pay index coverage."""
    m = INDEX.meta
    fs = sorted((DATA / "whys").glob("*.json")) if (DATA / "whys").exists() else []
    nets = sorted({int(p.name.split("_")[0]) for p in fs if p.name.split("_")[0].isdigit()})
    return {"native_runners": _engines(), "index": {"head": m.get("head"), "first_point": m.get("first_point"),
            "last_point": m.get("last_point"), "subnets": m.get("subnets"), "drops": len(m.get("drops", []))},
            "bundled_verdicts": len(fs), "bundled_verdict_subnets": len(nets), "bundled_verdict_netuids": nets}


# ============================================================================================ pages
def _page(name):
    return FileResponse(STATIC / "why" / name, headers={"Cache-Control": "no-cache"})


@router.get("/why/{netuid}/{uid}", include_in_schema=False)
def page_why(netuid: int, uid: int):
    return _page("why.html")


@router.get("/drops", include_in_schema=False)
def page_drops():
    return _page("drops.html")


def warm():
    """Import the engine and start the worker before the first question arrives."""
    def go():
        try:
            from . import why  # noqa: F401
            import bittensor  # noqa: F401
            INDEX.meta
            if os.environ.get("YUMA_WHY_OFFLINE") != "1":
                _ensure_worker()
            REFRESH.start()
        except Exception:  # noqa: BLE001
            pass
    threading.Thread(target=go, daemon=True).start()
