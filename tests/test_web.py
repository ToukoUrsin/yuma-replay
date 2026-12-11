"""HTTP API: input validation and the Null-consensus refusal, on the bundled snapshot."""
from fastapi.testclient import TestClient

from yumareplay import explain
from yumareplay.web import app, store

c = TestClient(app)


def test_explain_example():
    r = c.get("/api/explain", params={"netuid": 18, "uid": "106"})
    assert r.status_code == 200
    d = r.json()
    assert d["uid"] == 106 and d["source"]["kind"] == "snapshot"
    assert abs(d["incentive"] - d["chain_incentive"]) < 1e-3


def test_bad_uids():
    assert c.get("/api/explain", params={"netuid": 18, "uid": "-1"}).json()["detail"].startswith("UID -1 is not registered")
    assert "neither a UID" in c.get("/api/explain", params={"netuid": 18, "uid": "1.5"}).json()["detail"]
    assert c.get("/api/explain", params={"netuid": 18, "uid": ""}).status_code == 400
    assert c.get("/api/explain", params={"netuid": 999, "uid": "1"}).status_code == 404


def test_summary_and_block_pin():
    s = c.get("/api/summary", params={"netuid": 18}).json()
    assert s["top"][0]["uid"] == 200 and s["validators_top"] and all(isinstance(u, int) for u in s["zero_sample"])
    d = c.get("/api/explain", params={"netuid": 18, "uid": "84", "block": s["block"]}).json()
    assert d["source"]["kind"] == "pinned" and d["block"] == s["block"] and d["earnings"]["dividends_exact"]
    w = c.get("/api/whatif", params={"netuid": 18, "uid": "106", "validator": 84, "weight": 0.37, "kappa": 0.4, "block": s["block"]}).json()
    assert w["after"] > w["before"] and w["alpha_after"] > 0
    assert c.get("/api/whatif", params={"netuid": 18, "uid": "106", "validator": 84}).status_code == 400


def test_errors_are_plain_and_api_is_open():
    r = c.get("/api/explain", params={"netuid": 18, "uid": "106", "block": 1})
    assert r.status_code == 404 and "Block 1" in r.json()["detail"] and "Error" not in r.json()["detail"]
    r = c.get("/api/summary", params={"netuid": 18}, headers={"Origin": "https://example.org"})
    assert r.headers.get("access-control-allow-origin") == "*"


def test_whatif_prices_validator_dividends():
    s = c.get("/api/summary", params={"netuid": 18}).json()
    w = c.get("/api/whatif", params={"netuid": 18, "uid": "106", "validator": 84, "weight": 0.37, "dividends_of": 84, "block": s["block"]}).json()
    assert w["dividends"]["uid"] == 84 and w["dividends"]["before"] > 0.5 and w["dividends"]["after"] != w["dividends"]["before"]


def test_whatif_rejects_non_validator():
    r = c.get("/api/whatif", params={"netuid": 18, "uid": "106", "validator": 200, "weight": 0.2})
    assert r.status_code == 400 and "not a validator" in r.json()["detail"]


def test_null_consensus_refused():
    nulls = [n for n in store.netuids() if not explain.is_yuma(store.get(n))]
    assert nulls, "snapshot has Null-consensus subnets"
    assert all(s["netuid"] not in nulls for s in c.get("/api/subnets").json())
    r = c.get("/api/explain", params={"netuid": nulls[0], "uid": "0"})
    assert r.status_code == 422 and "Null consensus" in r.json()["detail"]


def test_pinned_reads_stay_out_of_shared_history():
    import copy
    from yumareplay import store as st_mod
    x = store.get(64)
    before = [h.block for h in store.history(64)]
    old = copy.deepcopy(x)
    old.block = min(before) - 7 * 360
    store.pinned[(64, old.block)] = old              # as if a visitor opened a link to an older epoch
    try:
        assert [h.block for h in store.history(64)] == before
        d = c.get("/api/explain", params={"netuid": 64, "uid": "0", "block": old.block}).json()
        assert d["block"] == old.block and d["history"]["epochs"][-1]["block"] == old.block
        assert len(c.get("/api/explain", params={"netuid": 64, "uid": "0"}).json()["history"]["epochs"]) == len(before)
    finally:
        store.pinned.pop((64, old.block), None)
    saved = store._reads
    store._reads = [__import__("time").time()] * st_mod.READS_PER_MIN   # the minute's chain reads are used up
    try:
        r = c.get("/api/explain", params={"netuid": 64, "uid": "0", "block": 123})
        assert r.status_code == 429 and "Too many chain reads" in r.json()["detail"]
    finally:
        store._reads = saved


def test_clipping_wall_matches_numbers():
    rows = c.get("/api/clipping").json()
    k = c.get("/api/numbers").json()["clipping"]
    assert len(rows) == k["validators"]
    assert sum(r["clipped"] > 0.5 for r in rows) == k["clipped_over_50pct"]
    assert sum(r["clipped"] > 0.1 for r in rows) == k["clipped_over_10pct"]

def test_openapi_and_docs_redirect_and_title():
    r = c.get("/openapi.json", follow_redirects=False)
    assert r.status_code in (307, 308) and r.headers["location"] == "/api/openapi.json"
    r = c.get("/docs", follow_redirects=False)
    assert r.status_code in (307, 308) and r.headers["location"] == "/api/docs"
    spec = c.get("/api/openapi.json").json()
    assert spec["info"]["title"] == "Yuma Debugger"
    for p in ("/api/why/", "/api/drops", "/api/lookup", "Yuma Replay", "/api/explain", "/api/history", "/api/preflight"):
        assert p in spec["info"]["description"]
    assert "<title>Yuma Debugger" in c.get("/api/docs").text


def test_clock_uses_chain_head(monkeypatch):
    monkeypatch.setattr(store, "head_block", lambda: (9700000, __import__("time").time() - 5))
    d = c.get("/api/clock").json()
    assert d["chain_head"] == 9700000 and 4 <= d["chain_head_age_s"] < 60 and d["block_s"] == 12 and d["now"] > 1.7e9
    monkeypatch.setattr(store, "head_block", lambda: (None, None))
    d = c.get("/api/clock").json()
    assert d["chain_head"] is None and "index_head" in d          # the pages fall back to the index head


def test_preflight_no_permit_answers_before_any_chain_read(monkeypatch):
    x = store.get(18)
    no = next(u for u in range(x.n) if not x.validator_permit[u])
    yes = next(u for u in range(x.n) if x.validator_permit[u])

    def boom(*a, **k):
        raise AssertionError("pre-flight read the chain head for an input it could refuse at once")
    monkeypatch.setattr(store, "current", boom)
    monkeypatch.setattr(store, "permits", lambda n: (list(store.get(n).validator_permit), "the test"))
    t = __import__("time").time()
    r = c.get("/api/preflight", params={"netuid": 18, "validator": str(no)})
    assert r.status_code == 422 and "no validator permit" in r.json()["detail"] and __import__("time").time() - t < 1
    hk = x.meta["hotkeys"][no]
    assert c.get("/api/preflight", params={"netuid": 18, "validator": hk}).status_code == 422
    assert c.get("/api/preflight", params={"netuid": 18, "validator": "nope"}).status_code == 400
    assert c.get("/api/preflight", params={"netuid": 18, "validator": ""}).status_code == 400
    import pytest
    with pytest.raises(AssertionError):    # a permitted UID goes on to the head read
        c.get("/api/preflight", params={"netuid": 18, "validator": str(yes)})


def test_newest_read_becomes_the_default_view(monkeypatch):
    """A live read of a newer epoch (the refresher, or "Replay the latest epoch") moves the default view, so explain's
    default block is never older than the newest epoch history holds."""
    import copy
    from yumareplay import chain
    from yumareplay.store import Store
    s = Store()
    x = s.get(18)
    newer = copy.deepcopy(x)
    newer.block = x.block + 361
    newer.meta["recorded_at"] = "2026-12-11T09:00:00Z"
    monkeypatch.setattr(chain, "connect", lambda *a, **k: object())
    monkeypatch.setattr(chain, "fetch_epoch_inputs", lambda st, n, **k: newer)
    monkeypatch.setattr(chain, "fetch_bonds", lambda st, n, E: None)
    y, status = s.refresh(18)
    assert status == "live" and s.get(18).block == newer.block == s.history(18)[-1].block
    assert s.source(18)["kind"] == "live"
    assert x.block in [h.block for h in s.history(18)]           # the recorded epoch stays in history


def test_stale_default_view_waits_for_the_fresh_read(monkeypatch):
    import copy, threading, time as _t
    from yumareplay import web
    x0 = store.get(18)
    newer = copy.deepcopy(x0)
    newer.block = x0.block + 361

    def fake_freshen(n):
        _t.sleep(0.2)
        store.cache[n] = newer
        store.view_read_at[n] = _t.time()
        return "live"
    monkeypatch.setattr(web, "FRESHEN", True)
    monkeypatch.setattr(store, "stale", lambda n: n not in store.view_read_at)
    monkeypatch.setattr(store, "freshen", fake_freshen)
    try:
        d = c.get("/api/explain", params={"netuid": 18, "uid": "106"}).json()
        h = c.get("/api/history", params={"netuid": 18, "uid": "106"}).json()
        assert d["block"] == newer.block == h["epochs"][-1]["block"] == d["history"]["epochs"][-1]["block"]
    finally:
        store.cache[18] = x0
        store.view_read_at.pop(18, None)
