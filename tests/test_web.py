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
