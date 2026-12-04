"""HTTP API + static UI. Run: uvicorn yumareplay.web:app"""
from __future__ import annotations

import json, re
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import explain
from .store import Store

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
store = Store()
app = FastAPI(title="Yuma Replay", description="Replays a Bittensor subnet's last Yuma epoch and explains one UID's incentive. Read-only.",
              docs_url="/api/docs", openapi_url="/api/openapi.json")


def _x(netuid: int, live: bool = False):
    note = None
    if live:
        x, status = store.refresh(netuid)
        if status != "live":
            note = f"The chain did not answer ({status}); showing the last epoch we have."
    else:
        x = store.get(netuid)
    if x is None:
        raise HTTPException(404, f"Subnet {netuid} is not in this snapshot. Pick one from the list.")
    src = store.source(netuid)
    if note:
        src["note"] = note
    return x, src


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
    return {"ok": True, "subnets": len(store.netuids())}


@app.get("/api/numbers")
def numbers():
    return JSONResponse(json.loads((ROOT / "numbers.json").read_text()))


@app.get("/api/subnets")
def subnets():
    """Subnets that run Yuma consensus (Null-consensus subnets are not replayed)."""
    out = []
    for n in store.netuids():
        x = store.get(n)
        if explain.is_yuma(x):
            out.append({"netuid": n, "name": x.meta.get("name", ""), "block": x.block, "n": x.n, **store.source(n)})
    return out


@app.get("/api/explain")
def api_explain(netuid: int = Query(..., ge=0, le=4096), uid: str = Query(""), live: bool = False):
    """Why one UID (or hotkey) earned what it earned in the subnet's last epoch. live=1 re-reads the chain first."""
    x, src = _x(netuid, live)
    u = _uid(x, uid)
    out = explain.explain_uid(x, u)
    if not out["ok"]:
        raise HTTPException(422 if out.get("unsupported") else 404, out["error"])
    out["source"] = src
    out["summary"] = explain.subnet_summary(x)
    out["history"] = explain.history(store.history(netuid), u)
    return out


@app.get("/api/history")
def api_history(netuid: int = Query(..., ge=0, le=4096), uid: str = Query("")):
    """One UID across the recorded epochs: replayed and stored incentive per epoch, why, and which validator's weight moved."""
    x, _ = _x(netuid)
    _yuma(x)
    return explain.history(store.history(netuid), _uid(x, uid))


@app.get("/api/whatif")
def api_whatif(netuid: int = Query(..., ge=0, le=4096), uid: str = Query(""), validator: int | None = None,
               weight: float | None = Query(None, ge=0, le=1), kappa: float | None = Query(None, ge=0, le=1),
               drop: int | None = None):
    """Replay the same epoch with one change: a validator's weight to the UID, kappa, or one validator removed."""
    x, _ = _x(netuid)
    _yuma(x)
    u = _uid(x, uid)
    try:
        return explain.what_if(x, u, validator=validator, weight=weight, kappa=kappa, drop_validator=drop)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")
