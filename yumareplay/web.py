"""HTTP API + static UI. Run: uvicorn yumareplay.web:app"""
from __future__ import annotations

import json, os, re, time
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import explain, whyweb
from .whyweb import router as why_router
from .store import READS_PER_MIN, Store

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
store = Store()
FRESHEN = os.environ.get("YR_FRESHEN") == "1"   # the deployed site: a stale default view is re-read from the chain
FRESH_WAIT_S = 8.0   # a visitor opening a stale subnet waits this long for its newest epoch before getting the held one


def _version() -> str:
    try:
        return version("yumareplay")
    except PackageNotFoundError:
        return "dev"


DESCRIPTION = """Why did a Bittensor miner's or validator's pay drop? Read-only: it reads the public chain (and its archive) and never signs anything.

**Yuma Debugger** (the front page):

* `GET /api/lookup?q=` finds the subnets and UIDs a hotkey (or "SN34 86") holds, with their recent pay drops.
* `GET /api/why/{netuid}/{uid}` returns the verdict for one UID's pay drop: the epoch where its stored pay fell, that epoch
  rerun in subtensor's own Rust epoch code, and the input that caused it (proven by undoing it). `POST` starts the run when
  no verdict is held yet; poll `GET /api/job/{id}`. `/api/why/{netuid}/{uid}/issue.md` is the same verdict as Markdown.
* `GET /api/drops` lists the real pay drops on finney from the last 14 days, newest first; `GET /api/clock` is the one clock
  every page uses for "≈ N min ago".

**Yuma Replay** (/replay): replays a subnet's Yuma epoch (incentive, bonds, dividends) bit for bit and explains what one UID
earned: `/api/subnets`, `/api/explain`, `/api/history`, `/api/summary`, `/api/whatif`, and `/api/preflight` (what a
validator's new weights will do at the next epoch, before it sends them)."""

def _honesty() -> str:
    """The baseline in the API description, every number from numbers.json (as the README says it)."""
    try:
        n = json.loads((ROOT / "numbers.json").read_text())
        b, c = n["baseline"], n["whys"]["classes"]
        ci = b["topk_ci95_diff_pp"]
        return (f"\n\n**Against reading weight history** (`GET /api/numbers`, section `baseline`): on {b['n']} real drops, the "
                f"{b['multi_reached_90']} where a set of several changes brings back 90% or more get {b['multi_mean_set_restored_pct']}% "
                f"back on average from the replay's sets and {b['topk_heuristic_restored_pct']}% from a plain top-k weight-history "
                f"heuristic undoing as many validators (difference "
                f"{b['topk_diff_pp']} points, 95% CI {ci[0]} to {ci[1]}: it includes 0). The replay adds the check against the "
                f"chain and the cases stored Weights rows get wrong: commit-reveal masks ({c.get('commit_reveal_mask', 0)} of "
                f"{n['whys']['n']} stored verdicts), consensus clipping ({c.get('consensus_clipped', 0)}), ghost commits "
                f"({c.get('ghost_commit_validator', 0) + c.get('ghost_commit', 0)}) and interchangeable sets at kappa.")
    except (OSError, KeyError, ValueError, TypeError):
        return ""


DESCRIPTION += _honesty()

app = FastAPI(title="Yuma Debugger", description=DESCRIPTION, docs_url="/api/docs", openapi_url="/api/openapi.json", version=_version())
# read-only JSON: any site, notebook or bot may call it from a browser
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"], allow_headers=["*"])


def _x(netuid: int, live: bool = False, block: int | None = None):
    note = None
    if block is not None and not live:
        if store.get(netuid) is None:
            raise HTTPException(404, f"Subnet {netuid} is not in this snapshot. Pick one from the list.")
        x, status = store.at(netuid, block)
        cur = store.latest.get(netuid) or store.get(netuid)
        if x is None:
            if status == "busy":
                raise HTTPException(429, f"Too many chain reads right now: links to epochs we do not hold re-read the chain, at most "
                                         f"{READS_PER_MIN} a minute for all visitors. Try again in a minute, or open the newest epoch we hold (block {cur.block:,}).")
            if status.startswith("no epoch"):
                raise HTTPException(404, f"Subnet {netuid} did not run an epoch at block {block:,}. Links from this site carry the block of an epoch; "
                                         f"the newest one we hold is block {cur.block:,}.")
            raise HTTPException(404, f"Block {block:,} cannot be replayed for subnet {netuid}: the public endpoint keeps full chain state only for recent "
                                     f"blocks (and the block must already exist). The newest epoch we hold is block {cur.block:,}.")
        src = {"kind": "pinned", "read_at": x.meta.get("recorded_at"), "block": x.block, "latest_block": cur.block if cur else None}
        return x, src
    if store.get(netuid) is None:
        raise HTTPException(404, f"Subnet {netuid} is not in this snapshot. Pick one from the list.")
    src = None
    if live:
        x, status = store.refresh(netuid)
        if x is not None:
            src = {"kind": "live", "read_at": store.read_at(netuid)}
        if status == "same":
            note = f"The chain has not run a newer epoch of subnet {netuid} yet; this is still the epoch at block {x.block:,}."
        elif status == "recent":
            note = "This subnet was re-read from the chain under two minutes ago; showing that read."
        elif status != "live":
            note = f"The chain did not answer ({status}); showing the recorded epoch."
    if src is None:
        if FRESHEN and store.stale(netuid):
            # the default view moves to its newest epoch on chain, read in the background; wait a few seconds for it so
            # this answer (and the history that follows) is that epoch, not one hours older
            ev = store.freshen_later(netuid)
            if ev is not None:
                ev.wait(FRESH_WAIT_S)
        x = store.get(netuid)
        src = store.source(netuid)
    src["block"] = x.block
    if note:
        src["note"] = note
    return x, src


def _hist(netuid: int, x):
    # the recorded epochs up to this one, ending with this epoch itself (also when it was read only for a pinned link)
    return [h for h in store.history(netuid, x.block) if h.block != x.block] + [x]


def _uid(x, who: str) -> int:
    who = (who or "").strip()
    if not who:
        raise HTTPException(400, "Enter a UID (a whole number) or a hotkey.")
    if re.fullmatch(r"-?\d+", who):
        u = int(who)
        if not 0 <= u < x.n:
            raise HTTPException(404, f"UID {u} is not registered on subnet {x.netuid} (it has UIDs 0-{x.n - 1}).")
        return u
    if not re.fullmatch(r"5[1-9A-HJ-NP-Za-km-z]{40,60}", who):
        raise HTTPException(400, "That is neither a UID (a whole number) nor an SS58 hotkey.")
    hks = x.meta.get("hotkeys") or []
    if who in hks:
        return hks.index(who)
    raise HTTPException(404, f"That hotkey is not registered on subnet {x.netuid}.")


def _yuma(x):
    if not explain.is_yuma(x):
        raise HTTPException(422, f"Subnet {x.netuid} runs the Null consensus, not Yuma, so Yuma Replay cannot replay it.")


@app.get("/api/health")
def health():
    live = sum(1 for n in store.netuids() if n in store.view_read_at)
    return {"ok": True, "subnets": len(store.netuids()), "subnets_read_live": live, "freshen": FRESHEN,
            "refresher": {k: v for k, v in store.warm_state.items() if k != "since"}}


@app.get("/api/clock")
def clock():
    """The one clock behind every "≈ N min ago" on the pages: the chain head block now (12 s a block) and this server's
    time, plus the pay index's head. Ages are (head - block) x 12 s."""
    from .whyweb import INDEX, REFRESH
    REFRESH.kick()  # a woken machine's first request starts a pass when the last one is due
    head, read = store.head_block()
    m = INDEX.meta
    now = time.time()
    return {"now": round(now, 1), "chain_head": head, "chain_head_age_s": None if read is None else round(now - read, 1),
            "block_s": 12, "index_head": m.get("head"), "index_last_point": m.get("last_point"),
            "index_generated_at": m.get("refreshed_at") or m.get("generated_at"), "index": REFRESH.view()}


@app.api_route("/openapi.json", methods=["GET", "HEAD"], include_in_schema=False)
def openapi_moved():
    return RedirectResponse("/api/openapi.json", status_code=308)


@app.get("/docs", include_in_schema=False)
def docs_moved():
    return RedirectResponse("/api/docs", status_code=308)


@app.get("/api/numbers")
def numbers():
    return JSONResponse(json.loads((ROOT / "numbers.json").read_text()))


@app.get("/api/clipping")
def clipping():
    """Every active validator at the recorded epoch of each Yuma subnet, with the share of its row consensus clipped away."""
    return JSONResponse(json.loads((ROOT / "data" / "clipping_scan.json").read_text()))


@app.get("/api/subnets")
def subnets():
    """Subnets that run Yuma consensus (Null-consensus subnets are not replayed)."""
    out = []
    for n in store.netuids():
        x = store.get(n)
        if explain.is_yuma(x):
            out.append({"netuid": n, "name": x.meta.get("name", ""), "block": x.block, "n": x.n, **store.source(n)})
    return out


@app.get("/api/summary")
def api_summary(netuid: int = Query(..., ge=0, le=4096)):
    """One subnet at its latest epoch we hold: top earners, top validators by stake, some UIDs that earned nothing."""
    x, _ = _x(netuid)
    _yuma(x)
    return explain.subnet_summary(explain.main_epoch(x, store.bonds(netuid, x.block))[0])


@app.get("/api/explain")
def api_explain(netuid: int = Query(..., ge=0, le=4096), uid: str = Query(""), live: bool = False,
                block: int | None = Query(None, ge=0)):
    """Why one UID (or hotkey) earned what it earned. Default: the subnet's latest epoch we hold; block=E pins one epoch
    (re-read from the chain if needed); live=1 re-reads the chain's latest epoch first."""
    x, src = _x(netuid, live, block)
    u = _uid(x, uid)
    out = explain.explain_uid(x, u, store.bonds(netuid, x.block))
    if not out["ok"]:
        raise HTTPException(422 if out.get("unsupported") else 404, out["error"])
    out["source"] = src
    if out["earnings"] is None and out["is_validator"]:
        src["note"] = (src.get("note", "") + " " if src.get("note") else "") + \
            "The bonds for this epoch are not recorded and the chain did not return them, so its dividends, α and dividend sources are not shown here."
    out["summary"] = explain.subnet_summary(explain.main_epoch(x, store.bonds(netuid, x.block))[0])
    out["history"] = explain.history(_hist(netuid, x), u)
    return out


@app.get("/api/history")
def api_history(netuid: int = Query(..., ge=0, le=4096), uid: str = Query(""), block: int | None = Query(None, ge=0)):
    """One UID across the recorded epochs: replayed and stored incentive per epoch, why, and which validator's weight moved."""
    x, _ = _x(netuid, block=block)
    _yuma(x)
    return explain.history(_hist(netuid, x), _uid(x, uid))


@app.get("/api/whatif")
def api_whatif(netuid: int = Query(..., ge=0, le=4096), uid: str = Query(""), validator: int | None = None,
               weight: float | None = Query(None, ge=0, le=1), kappa: float | None = Query(None, ge=0, le=1),
               drop: int | None = None, block: int | None = Query(None, ge=0), dividends_of: int | None = None):
    """Replay the same epoch with changes applied together: a validator's weight to the UID, kappa, one validator removed.
    Results come as the chain would store them, plus alpha per epoch and per day at this epoch's emission."""
    x, _ = _x(netuid, block=block)
    _yuma(x)
    u = _uid(x, uid)
    if (validator is None) != (weight is None):
        raise HTTPException(400, "Give validator and weight together.")
    try:
        return explain.what_if(x, u, validator=validator, weight=weight, kappa=kappa, drop_validator=drop, b=store.bonds(netuid, x.block),
                               dividends_of=dividends_of)
    except ValueError as e:
        raise HTTPException(400, str(e))


def _preflight_quick(netuid: int, validator: str):
    """Input checks that need no head read: the UID or hotkey, Null consensus, and the validator permit (one storage
    read at the head, or the newest state held). Raises the same errors the full pre-flight would, in well under a second."""
    held = store.get(netuid)
    if held is None:
        return   # not in our snapshot (a new subnet): the head read decides
    _yuma(held)
    who = (validator or "").strip()
    if not who:
        raise HTTPException(400, "Enter the validator's UID (a whole number) or hotkey.")
    if not re.fullmatch(r"-?\d+", who):
        if not re.fullmatch(r"5[1-9A-HJ-NP-Za-km-z]{40,60}", who):
            raise HTTPException(400, "That is neither a UID (a whole number) nor an SS58 hotkey.")
        hks = held.meta.get("hotkeys") or []
        if who not in hks:
            return   # it may have registered since our epoch: the head read decides
        u = hks.index(who)
    else:
        u = int(who)
        if u < 0:
            raise HTTPException(400, "A UID is a whole number from 0 up.")
    permits, where = store.permits(netuid)
    if permits is None or u >= len(permits):
        return   # a UID past the end of what we hold: the head read decides (and says it is not registered)
    if not permits[u]:
        k = sum(permits)
        raise HTTPException(422, f"UID {u} has no validator permit on subnet {netuid} (per {where}), so the chain does not count its "
                                 f"weights and there is nothing to pre-flight. Only the {k} UIDs with a permit (the top stake holders) "
                                 "set weights that count; pick one of them, e.g. from the clipping list.")


@app.get("/api/preflight")
def api_preflight(netuid: int = Query(..., ge=0, le=4096), validator: str = Query(""), weights: str = Query("current"),
                  min_vtrust: float | None = Query(None, ge=0, le=1), max_drop: float | None = Query(None, ge=0, le=1),
                  max_clipped: float | None = Query(None, ge=0, le=1)):
    """Before a validator sends weights: its validator trust, clipped miners and dividends at the subnet's NEXT epoch,
    run on the chain as it stands now with the new row swapped in. weights: 162:0.7,72:0.3, JSON {"162": 0.7} or "current".
    pass=false when a threshold fails. Reads the chain head (reused for 60 s)."""
    from . import preflight as pf
    if netuid == 0:
        raise HTTPException(422, "Subnet 0 is the root network: it has no Yuma epoch and no miners, so there is nothing to pre-flight. Pick a subnet from 1 up.")
    _preflight_quick(netuid, validator)   # answers at once for inputs that cannot be pre-flighted, before the head read
    x, b, info, status = store.current(netuid)
    if x is None:
        if status == "busy":
            raise HTTPException(429, f"Too many chain reads right now (at most {READS_PER_MIN} a minute for all visitors). Try again in a minute.")
        raise HTTPException(404 if status == "subnet not found" else 503, f"Could not read subnet {netuid} from the chain ({status}).")
    _yuma(x)
    v = _uid(x, validator)
    if not weights.strip():
        raise HTTPException(400, "weights is empty: leave it out (or send weights=current) to check the current row.")
    try:
        row = pf.parse_row(weights)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if row is None and pf._stale(x, v) and x.weights.get(v):
        row = dict(x.weights[v])   # its weights are too old to count at the next epoch: show its current row sent again now
    try:
        out = pf.preflight(x, b, v, row, min_vtrust=min_vtrust, max_drop=max_drop, max_clipped=max_clipped)
    except ValueError as e:
        raise HTTPException(400, str(e))
    age = store.current_age(netuid) or 0
    out.update(blocks_left=max(0, info["blocks_left"] - int(age // 12)), read_at_block=info["head"], last_epoch=info["last_epoch"],
               read_age_s=int(age), stale=status == "stale",
               row_now={str(k): round(w, 6) for k, w in sorted(x.weights.get(v, {}).items(), key=lambda kv: -kv[1])[:256]})
    return out


@app.get("/", include_in_schema=False)
def front():
    """Yuma Debugger front door: one input, verdict first."""
    return FileResponse(STATIC / "why" / "front.html", headers={"Cache-Control": "no-cache"})


@app.get("/replay", include_in_schema=False)
def index():
    """Yuma Replay (replay, pre-flight, history), behind the new front door."""
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


app.include_router(why_router)
whyweb.warm()


app.mount("/static", StaticFiles(directory=STATIC), name="static")

if FRESHEN:   # warm the first screen's pre-flight (SN13) so the first visitor after a cold start does not wait on the chain
    import threading
    threading.Thread(target=lambda: store.current(13), daemon=True).start()
    store.warm()   # then every subnet's default view moves to its newest epoch on chain, a few a minute
