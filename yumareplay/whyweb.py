"""Hosted Yuma Debugger: front door, verdict pages, recent drops, and server-side `yuma why` jobs.

Answers come from, in order: a verdict precomputed and bundled in the image (data/whys/), a verdict computed on this
machine earlier (cache dir results/), or a new job that runs the same engine as the CLI (yumareplay.why) with archive
reads cached on disk. Pay history (bisect) is read from the bundled pay index (data/index/) when it covers the blocks.
"""
from __future__ import annotations

import json, os, queue, re, threading, time, uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse

from . import whydata
from .whydata import Archive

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
    """Stored Incentive of every subnet at every epoch of the scan window (scripts/index/), plus head facts and drops."""

    def __init__(self, root: Path):
        self.root = root
        self._meta = self._npz = None
        self._lock = threading.Lock()

    def _load(self):
        with self._lock:
            if self._meta is None:
                p = self.root / "meta.json"
                self._meta = json.loads(p.read_text()) if p.exists() else {"drops": [], "hotkeys": {}, "coverage": {}}
                import numpy as np
                q = self.root / "pay.npz"
                self._npz = {k: v for k, v in np.load(q).items()} if q.exists() else {}
                self._hk = {}
                for n, hs in self._meta.get("hotkeys", {}).items():
                    for u, h in enumerate(hs):
                        if h:
                            self._hk.setdefault(h, []).append((int(n), u))
                self._drops_by = {}
                for d in self._meta.get("drops", []):
                    self._drops_by.setdefault((d["netuid"], d["uid"]), []).append(d)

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
        import numpy as np
        b = self._npz.get(f"b{n}")
        if b is None or not len(b):
            return None
        tempo = int(self.meta["coverage"][str(n)]["tempo"])
        if tempo < 180 or block < b[0] or block > int(self._npz[f"x{n}"][0]):
            return None                       # sampled every 180 blocks: an epoch of a faster subnet could be missed
        i = int(np.searchsorted(b, block, side="right")) - 1
        if i + 1 < len(b) and b[i + 1] - b[i] > tempo + 1:
            return None                       # a hole in the scan: let the archive answer
        return i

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
        return {"blocks": [int(x) for x in b], "u16": [int(x) for x in m[:, u]]}


INDEX = Index(DATA / "index")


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


def find_result(n: int, u: int, e: int | None) -> dict | None:
    if e is None:
        ds = INDEX.drops_for(n, u)
        if not ds:  # no indexed drop: the newest verdict on file for this UID, if any (e.g. a UID nobody weights)
            have = sorted((int(p.stem.rsplit("_", 1)[1]), p) for d in _results_dirs() for p in d.glob(f"{n}_{u}_*.json"))
            for _, p in reversed(have):
                r = json.loads(p.read_text())
                if not _stale_miner_answer(r):
                    return r
            return None
        e = max(d["E2"] for d in ds)
    for d in _results_dirs():
        p = d / f"{_key(n, u, e)}.json"
        if p.exists():
            r = json.loads(p.read_text())
            if not _stale_miner_answer(r):
                return r
    return None


def _stale_miner_answer(r: dict) -> bool:
    """A verdict from before validator UIDs were asked about their dividends: the miner question on a UID that is itself
    a staked validator (it listed itself among the validators that do not weight it)."""
    if r.get("role"):
        return False
    tv = (r.get("who_weights") or {}).get("top_validators") or []
    return any(t.get("uid") == r.get("uid") and (t.get("stake_share") or 0) > 0 for t in tv)


def save_result(res: dict, n: int, u: int, e_req: int | None):
    rt = _results_dirs()[-1]
    E2 = (res.get("epochs") or {}).get("E2")
    body = json.dumps(res, default=str)
    for e in {E2, e_req} - {None}:
        (rt / f"{_key(n, u, e)}.json").write_text(body)


# ============================================================================================ jobs
JOBS: dict[str, dict] = {}
BY_KEY: dict[str, str] = {}
Q: "queue.Queue[str]" = queue.Queue()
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
            what = "dividends" if kw.get("series") is not None else "pay"
            push(f"Finding the epoch where {what} changed, blocks {frm:,} to {to:,}")
            return super().bisect(uid, frm, to, *a, **kw)

        def detect_role(self, uid, frm, to):
            r = super().detect_role(uid, frm, to)
            if r == "validator":
                push("This UID is a validator: asking about its dividends, not miner incentive")
            return r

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
        if e is not None:  # the index names both epochs already: start their dumps now, beside the identity checks
            E2 = INDEX.last_epoch(n, e)
            E1 = INDEX.last_epoch(n, E2 - 1) if E2 else None
            arch.prefetch(n, [x for x in (E2, E1) if x])
        def on_first(f):
            job["first"] = f
            push(f"First read ready ({f['elapsed_s']:.1f} s); proof running")
        res = WebWhy(n, str(u), frm, to, "auto", arch, on_first=on_first).run()
    finally:
        W.attribute_row = orig
    return res


def window_for(n: int, u: int, e: int | None):
    """Blocks the engine searches. With an epoch E: [E-1, E], so the bisect lands on E at once (the block before an
    epoch still holds the previous epoch's stored pay). Without: the CLI's default (the last ~7 days to the head)."""
    return (e - 1, e) if e is not None else (None, None)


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
            job.update(status="done", result=res)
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


def submit(n: int, u: int, e: int | None) -> dict:
    _ensure_worker()
    with _wlock:
        k = _key(n, u, e)
        if k in BY_KEY and JOBS[BY_KEY[k]]["status"] in ("queued", "running"):
            return JOBS[BY_KEY[k]]
        jid = uuid.uuid4().hex[:12]
        job = {"id": jid, "key": k, "netuid": n, "uid": u, "e": e, "status": "queued", "steps": [], "queued_at": time.time(),
               "started": time.time()}
        JOBS[jid] = job
        BY_KEY[k] = jid
        Q.put(jid)
        return job


def _job_view(job: dict) -> dict:
    out = {k: job[k] for k in ("id", "netuid", "uid", "e", "status", "steps", "first") if k in job}
    if job["status"] == "queued":
        out["ahead"] = sum(1 for j in JOBS.values() if j["status"] in ("queued", "running") and j["queued_at"] < job["queued_at"])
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
    k = INDEX.n_uids(n)
    if k is None and INDEX.ok():
        raise HTTPException(404, f"Subnet {n} is not an active subnet in the index (head block {INDEX.meta.get('head', 0):,}).")
    if k is not None and not 0 <= u < k:
        raise HTTPException(404, f"SN{n} has UIDs 0-{k - 1}; UID {u} does not exist.")


def _pct(x) -> str:
    return f"{max(0.0, float(x or 0)) * 100:.0f}%"


def short_line(r: dict) -> str:
    """One plain sentence for a list row, from the verdict's structured fields (the verdict text is the long form)."""
    v = r.get("verdict") or {}
    c, s0, ms = v.get("class"), (r.get("singles") or [None])[0], r.get("minimal_set") or {}
    if c in ("validator_weights", "activity_cutoff", "ghost_commit") and s0 and s0.get("input", [None])[0] == "row":
        share = s0.get("stake_share_E2") if s0.get("stake_share_E2") is not None else s0.get("stake_share_E1")
        return (f"Validator UID {s0['input'][1]} ({_pct(share)} of stake) changed its weights; "
                f"undoing that alone brings back {_pct(s0.get('restored'))}.")
    if c == "validator_weights_set" and ms.get("steps"):
        ids = [f"UID {s['input'][1]}" if s["input"][0] in ("row", "stake") else str(s["input"][1]) for s in ms["steps"]]
        names = ids[0] if len(ids) == 1 else ", ".join(ids[:-1]) + " and " + ids[-1]
        return f"Validators {names} changed their weights together; undoing {'both' if len(ids) == 2 else f'all {len(ids)}'} brings back {_pct(ms.get('restored'))}."
    if c == "nobody_weights_you":
        return "No validator puts weight on this UID."
    if c and c.startswith("validator_dividends") or c in ("validator_steady", "validator_no_dividends"):
        t = v.get("text") or ""
        return t if len(t) <= 150 else t[:147].rsplit(" ", 1)[0] + "…"
    if c == "unexplained":
        return f"No tested input explains it: the best set of changes brings back {_pct(ms.get('restored'))}."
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
@router.get("/api/lookup")
def api_lookup(q: str = Query(""), netuid: int | None = Query(None, ge=0, le=4096)):
    """Resolve the front door's input: a hotkey (any subnet) or a UID with a subnet. Lists recent drops of each match."""
    q = q.strip()
    if not q:
        raise HTTPException(400, "Paste a hotkey, or type a UID and pick a subnet.")
    if re.fullmatch(r"\d{1,5}", q):
        if netuid is None:
            raise HTTPException(400, "A UID needs a subnet: type it as 'SN34 86' or pick the subnet.")
        u = int(q)
        _check_uid(netuid, u)
        matches = [(netuid, u)]
    elif SS58.fullmatch(q):
        matches = [m for m in INDEX.by_hotkey(q) if netuid is None or m[0] == netuid]
        if not matches:
            raise HTTPException(404, f"That hotkey holds no UID {'on SN%d ' % netuid if netuid is not None else ''}at the index head "
                                     f"(block {INDEX.meta.get('head', 0):,}). If it was deregistered, type its old UID and subnet.")
    else:
        raise HTTPException(400, "That is neither an SS58 hotkey (starts with 5, 48 characters) nor a UID number.")
    out = []
    for n, u in matches:
        ds = sorted(INDEX.drops_for(n, u), key=lambda d: -d["E2"])
        out.append({"netuid": n, "uid": u, "hotkey": INDEX.hotkey(n, u), "drops": [_drop_view(d) for d in ds[:5]]})
    return {"matches": out, "index_head": INDEX.meta.get("head")}


@router.get("/api/why/{netuid}/{uid}")
def api_why(netuid: int, uid: int, e: int | None = Query(None, ge=1)):
    """A verdict if one is ready (bundled or computed here before); else {status: "none"} and the page starts a job."""
    r = find_result(netuid, uid, e)
    if r is not None:
        return {"status": "done", "result": r, "series": INDEX.series(netuid, uid)}
    _check_uid(netuid, uid)
    k = _key(netuid, uid, e)
    if k in BY_KEY:
        return {"status": "running", "job": _job_view(JOBS[BY_KEY[k]]), "series": INDEX.series(netuid, uid)}
    return {"status": "none", "series": INDEX.series(netuid, uid)}


@router.post("/api/why/{netuid}/{uid}")
def api_why_run(netuid: int, uid: int, e: int | None = Query(None, ge=1)):
    """Start (or join) a server-side `yuma why` job for this UID; poll /api/job/{id}."""
    r = find_result(netuid, uid, e)
    if r is not None:  # answered already (bundled or earlier on this machine): no new archive reads
        return {"id": None, "netuid": netuid, "uid": uid, "e": e, "status": "done", "steps": [], "elapsed_s": 0.0, "result": r}
    _check_uid(netuid, uid)
    if e is None:
        ds = INDEX.drops_for(netuid, uid)
        if ds:
            e = max(d["E2"] for d in ds)
    return _job_view(submit(netuid, uid, e))


@router.get("/api/job/{jid}")
def api_job(jid: str):
    j = JOBS.get(jid)
    if j is None:
        raise HTTPException(404, "No such job on this machine (jobs live in memory; start it again from the page).")
    return _job_view(j)


@router.get("/api/why/{netuid}/{uid}/issue.md", response_class=PlainTextResponse)
def api_issue(request: Request, netuid: int, uid: int, e: int | None = Query(None, ge=1)):
    """The verdict as GitHub issue markdown (the CLI's --md), linking back to this page."""
    from . import verdict as V
    r = find_result(netuid, uid, e)
    if r is None:
        raise HTTPException(404, "No verdict yet for this UID; open its page to run one.")
    return V.to_markdown(r, str(request.base_url).rstrip("/"))


@router.get("/api/drops")
def api_drops(limit: int = Query(100, ge=1, le=1000), netuid: int | None = Query(None, ge=0, le=4096)):
    """Recent real pay drops on finney found by the index scan, newest first, with whether a verdict is ready."""
    m = INDEX.meta
    ds = [d for d in m.get("drops", []) if netuid is None or d["netuid"] == netuid]
    return {"head": m.get("head"), "generated_at": m.get("generated_at"), "first_point": m.get("first_point"),
            "last_point": m.get("last_point"), "subnets": m.get("subnets"), "rule": m.get("rule"), "total": len(ds), "drops": [_drop_view(d) for d in ds[:limit]]}


@router.get("/api/engines")
def api_engines():
    """Native runners in this image (subtensor's own epoch per runtime tag) and the pay index coverage."""
    m = INDEX.meta
    return {"native_runners": _engines(), "index": {"head": m.get("head"), "first_point": m.get("first_point"),
            "last_point": m.get("last_point"), "subnets": m.get("subnets"), "drops": len(m.get("drops", []))},
            "bundled_verdicts": len(list((DATA / "whys").glob("*.json"))) if (DATA / "whys").exists() else 0}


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
        except Exception:  # noqa: BLE001
            pass
    threading.Thread(target=go, daemon=True).start()
