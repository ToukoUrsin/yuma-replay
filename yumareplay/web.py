"""HTTP API + static UI. Run: uvicorn yumareplay.web:app"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import explain
from .store import Store

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
store = Store()
app = FastAPI(title="Yuma Replay", docs_url="/api/docs", openapi_url="/api/openapi.json")


def _x(netuid: int, live: bool = False):
    if live:
        x, status = store.refresh(netuid)
    else:
        x, status = store.get(netuid), "snapshot"
    if x is None:
        raise HTTPException(404, f"No data for subnet {netuid}.")
    return x, status


def _uid(x, who: str) -> int:
    who = (who or "").strip()
    if not who:
        raise HTTPException(400, "Enter a UID (a number) or a hotkey.")
    if who.isdigit():
        return int(who)
    hks = x.meta.get("hotkeys") or []
    if who in hks:
        return hks.index(who)
    raise HTTPException(404, f"That hotkey is not registered on subnet {x.netuid}.")


@app.get("/api/health")
def health():
    return {"ok": True, "subnets": len(store.netuids())}


@app.get("/api/numbers")
def numbers():
    return JSONResponse(json.loads((ROOT / "numbers.json").read_text()))


@app.get("/api/subnets")
def subnets():
    return [{"netuid": n, "name": store.get(n).meta.get("name", ""), "block": store.get(n).block, "n": store.get(n).n}
            for n in store.netuids()]


@app.get("/api/explain")
def api_explain(netuid: int = Query(..., ge=0, le=4096), uid: str = Query(""), live: bool = False):
    x, status = _x(netuid, live)
    out = explain.explain_uid(x, _uid(x, uid))
    if not out["ok"]:
        raise HTTPException(404, out["error"])
    out["source"] = status
    out["summary"] = explain.subnet_summary(x)
    return out


@app.get("/api/whatif")
def api_whatif(netuid: int, uid: str, validator: int | None = None, weight: float | None = Query(None, ge=0, le=1),
               kappa: float | None = Query(None, ge=0, le=1), drop: int | None = None):
    x, _ = _x(netuid)
    return explain.what_if(x, _uid(x, uid), validator=validator, weight=weight, kappa=kappa, drop_validator=drop)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")
