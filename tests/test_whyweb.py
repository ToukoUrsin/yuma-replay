"""Hosted Yuma Debugger routes (yumareplay.whyweb): pages, verdict API, issue markdown, lookup, drops, the pay index
behind the bisect, and a real server-side job replayed offline from the recorded SN34 case (needs the v499 runner)."""
import gzip, json, os, shutil, time
from pathlib import Path

import numpy as np
import pytest

HERE = Path(__file__).resolve().parent
WHY_CACHE = HERE / "fixtures" / "why" / "cache"
WHYS = HERE / "fixtures" / "whyweb" / "whys"


def _index_from_dumps(root: Path):
    """A small pay index built from the recorded SN34 native dumps (the chain's stored Incentive at both epochs)."""
    from yumareplay import native as N
    from yumareplay.whydata import ss58
    eps = {}
    hks = None
    for E in (9686593, 9686953):
        d = N.load(WHY_CACHE / "native" / f"34_{E}.json.gz")
        eps[E] = N.vec(d["chain_at_E"]["Incentive[34]"], 2)
        hks = [ss58(h) if h else "" for h in d["hotkeys"]]
    bl = sorted(eps)
    m = np.zeros((2, 256), dtype=np.uint16)
    for i, b in enumerate(bl):
        m[i, :len(eps[b])] = eps[b]
    (root / "index").mkdir(parents=True)
    np.savez_compressed(root / "index" / "pay.npz", b34=np.array(bl), i34=m, l34=np.array([256, 256], dtype=np.int16),
                        x34=np.array([9687000]))
    meta = {"head": 9687000, "generated_at": int(time.time()), "first_point": 9686500, "last_point": 9687000, "subnets": 1,
            "coverage": {"34": {"epochs": 2, "first": bl[0], "last": bl[1], "seen_until": 9687000, "tempo": 360, "gaps": 0}},
            "hotkeys": {"34": hks}, "reg": {"34": [9686500] * len(hks)}, "drops": [{"netuid": 34, "uid": 86, "E1": 9686593, "E2": 9686953, "u16_E1": 55704,
                                                 "u16_E2": 0, "rel_drop": 1.0, "hotkey": hks[86], "commit_reveal": True}]}
    (root / "index" / "meta.json").write_text(json.dumps(meta))
    return hks


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    root = tmp_path_factory.mktemp("web")
    data = root / "data"
    hks = _index_from_dumps(data)
    shutil.copytree(WHYS, data / "whys")
    cache = root / "cache"
    shutil.copytree(WHY_CACHE, cache)
    os.environ.update(YUMA_WEB_DATA=str(data), YUMA_WHY_CACHE=str(cache), YUMA_WHY_OFFLINE="1", YUMA_WHY_QUIET="1")
    from fastapi.testclient import TestClient
    import importlib
    import yumareplay.whyweb as ww
    importlib.reload(ww)
    import yumareplay.web as web
    importlib.reload(web)
    return {"client": TestClient(web.app), "ww": ww, "hks": hks, "data": data, "cache": cache}


def test_pages(env):
    c = env["client"]
    front = c.get("/")
    assert front.status_code == 200 and "Why did my pay drop?" in front.text
    assert "Pre-flight" in c.get("/replay").text           # the old app lives on behind the new front door
    assert c.get("/why/34/86?e=9686953").status_code == 200
    assert c.get("/drops").status_code == 200
    assert "Built by AI agents (Claude) run by Touko Ursin" in front.text


def test_bundled_verdict(env):
    r = env["client"].get("/api/why/34/86", params={"e": 9686953}).json()
    assert r["status"] == "done"
    res = r["result"]
    assert res["verdict"]["class"] == "validator_weights"
    assert res["match"]["E2"]["uids_equal"] == 256 and res["match"]["E2"]["exact"]
    assert "series" not in r                               # the pay series is its own endpoint (/api/series)
    # without ?e: yuma why's default search (last ~7 days) on the index, then that epoch's verdict
    d = env["client"].get("/api/why/34/86").json()
    assert d["status"] == "done" and d["result"]["epochs"]["E2"] == 9686953
    assert d["search"]["drop"]["E2"] == 9686953 and d["search"]["probes"] == [[9686593, 55704], [9686953, 0]]
    assert d["result"]["search"]["method"] == "scan"
    # a UID the index does not cover gets no old verdict from disk by default (SN50 is not in the test index)
    assert env["client"].get("/api/why/50/125").status_code == 404
    assert env["client"].get("/api/why/50/125", params={"e": 9695577}).json()["result"]["verdict"]["class"] == "nobody_weights_you"
    # POST on an answered question returns the answer, no new job
    p = env["client"].post("/api/why/34/86", params={"e": 9686953}).json()
    assert p["status"] == "done" and p["id"] is None and p["result"]["uid"] == 86


def test_issue_markdown_links_back(env):
    t = env["client"].get("/api/why/34/86/issue.md", params={"e": 9686953}).text
    assert t.startswith("### yuma why: SN34 UID 86")
    assert "http://testserver/why/34/86?e=9686953" in t


def test_lookup(env):
    c, hk = env["client"], env["hks"][86]
    r = c.get("/api/lookup", params={"q": hk}).json()
    assert r["matches"][0]["netuid"] == 34 and r["matches"][0]["uid"] == 86
    assert r["matches"][0]["drops"][0]["has_verdict"] is True
    assert c.get("/api/lookup", params={"q": "86"}).status_code == 400            # a UID needs a subnet
    assert c.get("/api/lookup", params={"q": "86", "netuid": 34}).json()["matches"][0]["uid"] == 86
    assert c.get("/api/lookup", params={"q": "999", "netuid": 34}).status_code == 404
    assert c.get("/api/lookup", params={"q": "hello"}).status_code == 400
    assert c.get("/api/why/77/1").status_code == 404                              # subnet not in the index


def test_drops(env):
    r = env["client"].get("/api/drops").json()
    assert r["total"] == 1 and r["drops"][0]["has_verdict"] and r["drops"][0]["verdict_class"] == "validator_weights"
    assert r["head"] and r["generated_at"]          # the page turns epochs into "≈ N h ago" from these


def test_prefetch_starts_both_dumps(env, monkeypatch):
    from yumareplay import native as N
    ww = env["ww"]
    seen = []
    monkeypatch.setattr(N, "dump", lambda n, E, log=None: seen.append((n, E)) or {"rpc_calls": 7})
    monkeypatch.setattr(N, "dump_many", lambda n, Es, on_done, url=None, log=None: [seen.append((n, E)) or on_done(E, {"rpc_calls": 7}, None) for E in Es])
    monkeypatch.setattr(N, "save", lambda d, p: Path(p).write_text("{}"))
    monkeypatch.setattr(N, "runner_path", lambda tag: Path(__file__))   # any existing file: "a runner exists"
    a = ww.IndexedArchive(root=env["cache"] / "pf", offline=False)
    a.prefetch(34, [9690000, 9689640])
    for f in list(ww._PREFETCH.values()):
        f.result(timeout=10)
    assert sorted(seen) == [(34, 9689640), (34, 9690000)]
    assert (env["cache"] / "pf" / "native" / "34_9690000.json.gz").exists()
    ww._PREFETCH.clear()
    off = ww.IndexedArchive(root=env["cache"] / "pf2", offline=True)
    off.prefetch(34, [9690360])
    assert not ww._PREFETCH                          # offline: never reads the archive


def test_index_answers_bisect_reads(env):
    ww = env["ww"]
    a = ww.IndexedArchive(root=env["cache"], offline=True)
    assert a.last_epoch(34, 9686953) == 9686953
    assert a.last_epoch(34, 9686952) == 9686593
    assert a.incentive(34, 9686700)[86] == 55704 and a.incentive(34, 9686960)[86] == 0
    assert a.stats["index"] == 4
    with pytest.raises(Exception):
        a.incentive(34, 9690000)            # past the index: goes to the archive, which is offline here


def test_job_runs_engine(env):
    from yumareplay import native as N
    if not N.runner_path("v499").exists():
        pytest.skip("no v499 runner on this machine")
    c = env["client"]
    env["ww"].window_for = lambda n, u, e: (9686000, 9687300)   # the blocks the recorded archive reads cover
    for p in (env["data"] / "whys").glob("34_86_*"):
        p.unlink()                            # force a real run
    j = c.post("/api/why/34/86", params={"e": 9686953}).json()
    for _ in range(120):
        j = c.get(f"/api/job/{j['id']}").json()
        if j["status"] in ("done", "error"):
            break
        time.sleep(0.5)
    assert j["status"] == "done", j.get("error")
    res = j["result"]
    assert res["verdict"]["class"] == "validator_weights" and res["minimal_set"]["restored"] == 1.0
    assert res["engine"]["kind"] == "native" and res["match"]["E2"]["exact"]
    steps = {s["src"]: s for s in res["trace"]["E2"]}
    assert steps["run_epoch.rs:1008"]["name"] == "Consensus" and steps["run_epoch.rs:1008"]["value"] == 0
    assert any("Replaying epoch" in s["text"] for s in j["steps"])
    # phase 1 came out before the replay: the job carried the first read, then the proof replaced it
    assert j["first"]["phase"] == 1 and j["first"]["label"] == "first read, proof running"
    first_step = next(i for i, s in enumerate(j["steps"]) if s["text"].startswith("First read ready"))
    assert first_step < next(i for i, s in enumerate(j["steps"]) if "Replaying epoch" in s["text"])
    assert c.get("/api/why/34/86", params={"e": 9686953}).json()["status"] == "done"   # saved for the next visitor


def test_front_and_drops_share_one_clock_and_empty_ask_answers(env):
    """Both pages load the same why.js, which turns every epoch into "≈ N ago" from /api/clock (the chain head block),
    and the front page answers an empty submit with a visible message."""
    import re as _re
    c = env["client"]
    js = (Path(__file__).resolve().parents[1] / "static" / "why" / "why.js").read_text()
    front, drops = c.get("/").text, c.get("/drops").text
    v = {_re.search(r'why\.js\?v=(\d+)', p).group(1) for p in (front, drops)}
    assert len(v) == 1
    assert 'id="err"' in front and 'role="alert"' in front and 'id="index-line"' in front
    assert "Paste a hotkey, or type a subnet and UID" in js and "api(\"/api/clock\")" in js
    assert "Date.now() / 1000 - at" not in js            # no second clock (the visitor's) left in the age maths
    k = c.get("/api/clock").json()
    assert k["index_head"] == c.get("/api/drops").json()["head"]


# ------------------------------------------------------------------- input parsing, live head reads (inputs30-u2)
NEW_HK = "5HYuBAxRiuNhEasv85dVyDf78uoPuScLhtygUUDfEfzFDYFz"
COLD = "5GsbTgfvgCH4xdqSkiPb7EaBBFLHjWH5vfEALhJaewSFpZX9"


@pytest.mark.parametrize("q", ["SN34 86", "sn 34 uid 86", "SN34/86", "34 86", "subnet 34 uid 86", "netuid=34 86",
                               "https://hk-2026-bittensor-global-next.fly.dev/why/34/86", "why did my pay drop on sn34 uid 86?"])
def test_lookup_reads_every_spelling(env, q):
    r = env["client"].get("/api/lookup", params={"q": q})
    assert r.status_code == 200 and r.json()["go"] == "/why/34/86"


def test_lookup_hotkey_with_spaces_and_in_links(env):
    hk = env["hks"][86]
    for q in (f"  {hk} ", hk[:24] + " " + hk[24:], f"https://taostats.io/hotkey/{hk}"):
        r = env["client"].get("/api/lookup", params={"q": q}).json()
        assert [(m["netuid"], m["uid"]) for m in r["matches"]] == [(34, 86)]


def test_lookup_refusals_are_specific(env):
    c = env["client"]
    typo = "5FvTdWhAxn5du16LFB7eaEcTkwfYVwVw5AqSLWKibL513LNc"
    assert "not a valid address (checksum fails)" in c.get("/api/lookup", params={"q": typo}).json()["detail"]
    assert "SN0 is root: no Yuma epoch" in c.get("/api/lookup", params={"q": "SN0 UID 1"}).json()["detail"]
    r = c.get("/api/why/0/1")
    assert r.status_code == 404 and "SN0 is root" in r.json()["detail"]
    old = c.get("/api/lookup", params={"q": "SN34 86 at block 3000000"})
    assert old.status_code == 400 and "older than the pay index" in old.json()["detail"]
    assert c.get("/api/lookup", params={"q": "SN34 86 at block 9686960"}).json()["go"] == "/why/34/86?e=9686953"
    assert "/drops?netuid=34" in c.get("/api/lookup", params={"q": "my subnet 34, why did miner pay drop"}).json()["detail"]
    assert 'Examples: "SN34 86"' in c.get("/api/lookup", params={"q": "🤔💸"}).json()["detail"]


def test_verdict_says_when_the_uid_changed_hands(env, monkeypatch):
    ww, c = env["ww"], env["client"]
    monkeypatch.setattr(ww.HEAD, "uid_holder", lambda n, u: {"head": 9703600, "hotkey": NEW_HK, "registered_at": 9696391, "n": 256, "exists": True})
    r = c.get("/api/why/34/86", params={"e": 9686953}).json()["result"]
    t = r["holder_change"]["text"]
    assert t.startswith(f"UID 86 on SN34 has been held by {NEW_HK} since block 9,696,391; the drop below was the previous holder's")
    assert r["verdict"]["class"] == "validator_weights"       # the verdict itself is unchanged
    assert c.post("/api/why/34/86", params={"e": 9686953}).json()["result"]["holder_change"]["since"] == 9696391
    # same holder at the head: no note
    monkeypatch.setattr(ww.HEAD, "uid_holder", lambda n, u: {"head": 9703600, "hotkey": env["hks"][86], "registered_at": 1, "n": 256, "exists": True})
    assert "holder_change" not in c.get("/api/why/34/86", params={"e": 9686953}).json()["result"]


def test_lookup_uses_the_chain_head_not_the_stale_index(env, monkeypatch):
    ww, c, hk = env["ww"], env["client"], env["hks"][86]
    monkeypatch.setattr(ww.HEAD, "uid_holder", lambda n, u: {"head": 9703600, "hotkey": NEW_HK, "registered_at": 9696391, "n": 256, "exists": True})
    # it re-registered elsewhere on SN34: the live UID is offered, the lost one is named with its new holder
    monkeypatch.setattr(ww.HEAD, "hotkey_uids", lambda h: {"head": 9703600, "uids": [[34, 131, 9697891]]})
    r = c.get("/api/lookup", params={"q": hk}).json()
    assert r["source"] == "chain" and [(m["netuid"], m["uid"]) for m in r["matches"]] == [(34, 131)]
    assert r["former"][0]["text"].startswith(f"No longer holds SN34 UID 86: held by {NEW_HK} since block 9,696,391")
    # deregistered everywhere: says so, and links the old UID
    monkeypatch.setattr(ww.HEAD, "hotkey_uids", lambda h: {"head": 9703600, "uids": []})
    r = c.get("/api/lookup", params={"q": hk}).json()
    assert r["matches"] == [] and "it was deregistered" in r["message"] and r["former"][0]["uid"] == 86
    # the chain does not answer: the index answers, marked as such
    monkeypatch.setattr(ww.HEAD, "hotkey_uids", lambda h: None)
    assert c.get("/api/lookup", params={"q": hk}).json()["source"] == "index"


def test_lookup_names_a_coldkey_and_its_hotkeys(env, monkeypatch):
    ww, c = env["ww"], env["client"]
    monkeypatch.setattr(ww.HEAD, "hotkey_uids", lambda h: {"head": 9703600, "uids": []})
    monkeypatch.setattr(ww.HEAD, "coldkey", lambda ck: {"head": 9703600, "owned": 2, "hotkeys": [
        {"hotkey": env["hks"][135], "owned": True, "uids": [[0, 1, 5], [34, 135, 7]]},
        {"hotkey": NEW_HK, "owned": True, "uids": []}]})
    r = c.get("/api/lookup", params={"q": COLD}).json()
    assert r["message"].startswith("This is a coldkey, not a hotkey")
    assert r["coldkey"]["uids"] == [{"hotkey": env["hks"][135], "netuid": 34, "uid": 135}]   # root seat left out
    monkeypatch.setattr(ww.HEAD, "coldkey", lambda ck: {"head": 9703600, "owned": 0, "hotkeys": []})
    r = c.get("/api/lookup", params={"q": COLD})
    assert r.status_code == 404 and "owns no hotkeys" in r.json()["detail"]


def test_head_reads_against_a_fake_chain(monkeypatch):
    """whyhead.Head: batched Uids / BlockAtRegistration / Keys reads; a UID past SubnetworkN holds nobody."""
    from yumareplay import whyhead
    monkeypatch.setenv("YUMA_WHY_OFFLINE", "0")
    hk = "5FvYcv9yqJyFXJwdDdZS9iUMUqzCuM7zMGd77UwcUUkH9T8U"
    store = {"NetworksAdded": {(0,): True, (7,): True, (34,): True}, "Uids": {(0, hk): 3, (34, hk): 86},
             "BlockAtRegistration": {(34, 86): 9000000, (0, 3): 5, (7, 118): 9696391}, "Keys": {(7, 118): NEW_HK},
             "SubnetworkN": {(7,): 256, (34,): 256}, "OwnedHotkeys": {(COLD,): [hk]}, "StakingHotkeys": {(COLD,): [hk]}}

    class View:
        def query_batch(self, item, ps):
            return [store.get(item.name, {}).get(tuple(p)) for p in ps]

        def query(self, item, p):
            return store.get(item.name, {}).get(tuple(p))

    class St:
        block = 9703600

        def at(self, h):
            return View()
    h = whyhead.Head()
    monkeypatch.setattr(h, "_conn", lambda: St())
    assert h.hotkey_uids(hk) == {"head": 9703600, "uids": [[0, 3, 5], [34, 86, 9000000]]}
    assert h.uid_holder(7, 118) == {"head": 9703600, "hotkey": NEW_HK, "registered_at": 9696391, "n": 256, "exists": True}
    assert h.uid_holder(7, 300)["hotkey"] is None and h.uid_holder(99, 1)["exists"] is False
    ck = h.coldkey(COLD)
    assert ck["owned"] == 1 and ck["hotkeys"][0]["uids"][1] == [34, 86, 9000000]
    monkeypatch.setattr(h, "_conn", lambda: (_ for _ in ()).throw(RuntimeError("down")))
    assert h.hotkey_uids("5Other") is None             # the chain does not answer: None, the caller falls back


# ------------------------------------------------------------------------------------------- 12 Dec fixes
def test_default_search_matches_cli_rule(env):
    """The page's default search is yuma why's (why._falls): one drop rule, more than 30% from at least 1,000 u16; the
    newest drop is the pick."""
    from yumareplay import why as W
    pts = [[1, 100, ""], [2, 4000, ""], [3, 3000, ""], [4, 9000, ""], [5, 2000, ""], [6, 8000, ""]]
    f = W._falls(pts, W.MIN_REL_DROP)
    assert [x["to_block"] for x in f] == [5]              # 9000 -> 2000 inside the window, though 100 -> 8000 end to end
    assert W._falls([[1, 1000], [2, 950]]) == []          # 5% is no drop, for a miner or a validator: one rule
    assert W._falls([[1, 4000], [2, 3000]]) == []         # 25% is no drop either
    s = env["ww"].index_search(34, 86)
    assert s["drop"]["E2"] == 9686953 and s["from"] == 9686500 and s["index_reads"] == 2


def test_index_refresh_appends_epochs_and_drops(tmp_path):
    from yumareplay import whyweb as ww
    root = tmp_path / "idx"
    root.mkdir()
    b = np.array([1000, 1360])
    m = np.zeros((2, 256), dtype=np.uint16)
    m[:, 5] = 5000
    np.savez(root / "pay.npz", b7=b, i7=m, l7=np.array([8, 8], dtype=np.int16), x7=np.array([1400]))
    meta = {"head": 1400, "last_point": 1400, "first_point": 1000, "generated_at": 1, "coverage": {"7": {"tempo": 360, "epochs": 2}},
            "tempo": {"7": 360}, "hotkeys": {"7": ["h%d" % i for i in range(8)]}, "reg": {"7": [1] * 8}, "drops": [],
            "owner_hotkey": {"7": "h0"}, "mechanisms": {"7": 1}, "consensus": {"7": "Yuma"}}
    (root / "meta.json").write_text(json.dumps(meta))

    class Chain:
        requests = 0
        def head(self):
            return 2500
        def batch(self, block, item, params):
            E = 1000 + (block - 1000) // 360 * 360
            if item == "LastMechansimStepBlock":
                return [E for _ in params]
            if item == "Incentive":
                return [[0, 0, 0, 0, 0, 5000 if E < 2080 else 1000, 0, 0] for _ in params]
            if item == "SubnetworkN":
                return [8]
            if item == "Keys":
                return ["h%d" % u for _, u in params]
            if item == "BlockAtRegistration":
                return [1 for _ in params]
            raise KeyError(item)

    live = tmp_path / "live"
    idx = ww.Index(root, live)
    r = ww.refresh_index(idx, Chain(), now=1e9)
    assert r["error"] is None and r["epochs_added"] == 3 and r["drops_added"] == 1
    s = idx.series(7, 5)
    assert s["blocks"] == [1000, 1360, 1720, 2080, 2440] and s["u16"][-2:] == [1000, 1000] and s["seen_until"] == 2480
    d = idx.meta["drops"][0]
    assert (d["E1"], d["E2"], d["u16_E1"], d["u16_E2"], d["uid"]) == (1720, 2080, 5000, 1000, 5)
    assert idx.meta["last_point"] == 2480 and idx.meta["refreshed_at"] == 1e9
    # the extended copy is used at the next start (it reaches further than the bundled one)
    assert ww.Index(root, live).series(7, 5)["blocks"][-1] == 2440
    # nothing new: a second pass adds nothing and keeps the drops
    r2 = ww.refresh_index(idx, Chain(), now=1e9 + 60)
    assert r2["epochs_added"] == 0 and len(idx.meta["drops"]) == 1


def test_refresher_state_is_honest(env, monkeypatch):
    ww = env["ww"]
    v = ww.REFRESH.view()
    assert v["updating"] is False and v["auto"] is False   # offline tests: no background refresh
    assert ww.REFRESH.kick() is False
    d = env["client"].get("/api/drops").json()
    assert "index" in d and d["last_point"] == 9687000
    c = env["client"].get("/api/clock").json()
    assert c["index"]["last_point"] == 9687000
    js = (ww.STATIC / "why" / "why.js").read_text()
    assert "Updating now" in js and "agoText(d.last_point)" in js


def test_old_texts_reworded():
    from yumareplay.whyweb import normalise
    r = {"registered_at": 9631000, "checks": [
        {"code": "a", "text": "UID 18 has had hotkey 5DPG…k9fb from block 9,631,538 to 9,631,539."},
        {"code": "g", "text": "Validator UID 252: checked 0 reveal(s) in blocks 9,695,001..9,695,100: each came in commit order."}],
        "verdict": {"text": "Steady. Validator UID 252: checked 0 reveal(s) in blocks 1..2: each came in commit order."}}
    n = normalise(r)
    assert n["checks"][0]["text"] == "UID 18 has had hotkey 5DPG…k9fb since it registered at block 9,631,000."
    assert "no weight commit was revealed in blocks 9,695,001..9,695,100" in n["checks"][1]["text"]
    assert "checked 0" not in json.dumps(n)


def test_ghost_text_when_nothing_was_revealed(monkeypatch):
    from yumareplay import why as W

    class A:
        def last_epoch(self, n, b):
            return 9695000
    monkeypatch.setattr(W, "commits", lambda *a: set())
    g = W.ghost_for_validator(A(), 1, 252, "hk", 9695100)
    assert g["text"] == "no weight commit was revealed in blocks 9,695,001..9,695,100, so there is no reveal order to check"


def test_openapi_redirect_get_and_head(env):
    c = env["client"]
    for m in (c.get, c.head):
        r = m("/openapi.json", follow_redirects=False)
        assert r.status_code == 308 and r.headers["location"] == "/api/openapi.json"


def test_series_endpoint(env):
    s = env["client"].get("/api/series/34/86").json()
    assert s["blocks"] == [9686593, 9686953] and s["u16"] == [55704, 0] and s["seen_until"] == 9687000
    assert env["client"].get("/api/series/77/1").status_code == 404


def test_replay_page_is_a_debugger_page(env):
    t = env["client"].get("/replay").text
    assert '<a class="dbg-mark" href="/">Yuma Debugger</a>' in t and ">Yuma Replay<" not in t
    assert "this page runs the Python port of the epoch (it matched the chain on 118 of 121 subnets, 3 Dec)" in t
    assert "the verdict pages run subtensor's own epoch code" in t
    assert t.count("118 of 121") == 1


def test_verdict_page_buttons_and_search(env):
    js = (env["ww"].STATIC / "why" / "why.js").read_text()
    assert '<button class="btn quiet" id="open-trace" type="button" aria-controls="trace" aria-expanded="false">' in js
    assert 'href="#trace" id="open-trace"' not in js
    assert "function searchView" in js and "How the epoch was found" in js
    # the recorded SN34 verdict keeps the 11 bisect probes the page lists
    r = json.loads((WHYS / "34_86_9686953.json").read_text())
    assert r["bisect"]["n_probes"] == len(r["bisect"]["probes"]) == 11


# ---- build 13: one story of how the epoch was found; validators get the dividend search; one rounding
def test_present_calls_a_two_epoch_window_pinned():
    """A verdict saved with a 1-2 block window (the page's old ?e= jobs) is shown as an epoch pinned by the link:
    one Checks line that says so, the search panel gone, and a reproduce command that pins the same epoch."""
    from yumareplay import whyweb as WW
    r = json.loads((WHYS / "50_125_9695577.json").read_text())
    r = {**r, "query": {**r["query"], "from_resolved": 9695576, "to_resolved": 9695577}, "search": {"method": "scan"},
         "checks": r["checks"] + [{"code": "d", "status": "pass", "text": "Searched blocks 9,695,576..9,695,577: stored incentive "
                                   "read at 2 epochs from the archive; no fall."}],
         "bisect": {"from": 9695576, "to": 9695577, "u16_from": 0, "u16_to": 0, "probes": [], "n_probes": 0}}
    p = WW.present(r)
    assert p["bisect"]["method"] == "pinned" and p["bisect"]["pin_source"] == "link" and "search" not in p
    d = [c for c in p["checks"] if c["code"] == "d"]
    assert len(d) == 1 and d[0]["text"].startswith("Epoch 9,695,577 pinned by the link (?e=)") and "2 epochs" not in d[0]["text"]
    assert p["reproduce"] == "yuma why 125 --netuid 50 --epoch 9695577"
    blob = json.dumps(p)
    assert "9,695,576..9,695,577" not in blob and "epochs read" not in blob


def test_present_shows_the_default_search_everywhere(env):
    """Without ?e= the default search picked the epoch: the Checks line, the panel and the reproduce command all tell
    that search, not the 2-epoch read the job did."""
    ww = env["ww"]
    s = ww.index_search(34, 86)
    r = ww.present(ww._load_result(34, 86, 9686953), s)
    d = [c for c in r["checks"] if c["code"] == "d"]
    assert len(d) == 1 and d[0]["text"] == s["text"] == r["bisect"]["text"] == r["search"]["text"]
    assert r["reproduce"] == f"yuma why 86 --netuid 34 --from {s['from']} --to {s['to']}"
    pinned = ww.find_result(34, 86, 9686953)       # the same verdict at ?e=: its own recorded bisect, its own command
    assert "search" not in pinned or pinned["search"] is None


def test_validator_gets_the_dividend_search_not_the_incentive_drop(env, monkeypatch):
    """A validator's newest incentive drop (often its own self-weight) is not its question: /why/n/u for a validator
    runs the default-window job, which searches its stored dividends at every epoch of the window."""
    ww = env["ww"]
    monkeypatch.setattr(ww, "role_of", lambda n, u: "validator")
    r, target, s = ww.default_answer(34, 86)
    assert r is None and target is None and s is None
    j = env["client"].get("/api/why/34/86").json()
    assert j["status"] in ("none", "running") and "search" not in j and j.get("target") is None
    monkeypatch.setattr(ww, "role_of", lambda n, u: "miner")
    assert ww.default_answer(34, 86)[1] == 9686953


def test_stale_miner_answer_for_a_staked_validator():
    from yumareplay import whyweb as WW
    me = {"uid": 0, "role": "miner", "who_weights": {"top_validators": [{"uid": 0, "stake_share": 0.616}]}}
    assert WW._stale_miner_answer(me)
    assert not WW._stale_miner_answer({**me, "who_weights": {"top_validators": [{"uid": 0, "stake_share": 0.004}]}})
    assert not WW._stale_miner_answer({**me, "role": "validator"})


def test_one_rounding_everywhere():
    """Lists and lookup write shares as the verdict does: one decimal, so 99.6% is never "100%"."""
    from yumareplay import whyweb as WW
    assert WW._pct(0.996) == "99.6%" and WW._pct(1.0) == "100%" and WW._pct(0.99951) == "100%" and WW._pct(0.5) == "50%"
    steps = [{"input": ["row", v], "restored": x} for v, x in ((1, 0.4), (2, 0.7), (3, 0.9), (4, 0.996))]
    r = {"verdict": {"class": "validator_weights_set"}, "minimal_set": {"steps": steps, "restored": 0.996}, "singles": []}
    assert WW.short_line(r).endswith("undoing all 4 brings back 99.6%.")
    js = (Path(WW.STATIC) / "why" / "why.js").read_text()
    assert r'const pct = x => x == null ? "?" : (100 * x).toFixed(1).replace(/\.0$/, "") + "%";' in js
    # the rows note counts what it hides, and never says "less than 1% each" over rows it shows
    assert "bring back less than 1% each" not in js and "not listed, each bring" in js


def test_issue_markdown_uses_https_behind_the_proxy(env):
    t = env["client"].get("/api/why/34/86/issue.md", params={"e": 9686953}, headers={"x-forwarded-proto": "https"}).text
    assert "Full trace: https://testserver/why/34/86?e=9686953" in t and "http://testserver" not in t


def test_queue_wait_is_estimated(env):
    ww = env["ww"]
    ww.DURATIONS.clear()
    ww.DURATIONS.extend([30.0, 40.0, 50.0])
    now = time.time()
    ahead = [{"status": "running", "started": now - 10}, {"status": "queued", "started": now}]
    assert ww.wait_estimate(ahead) == 70        # 30 s left of a typical 40 s job, then one typical job
    ww.DURATIONS.clear()
    js = (Path(ww.STATIC) / "why" / "why.js").read_text()
    assert "function queueText" in js and "Answers already computed never wait" in js


# ------------------------------------------------------------------------------------------- build 14
def test_api_why_fills_the_link_with_this_site(env):
    """GET and POST /api/why return the verdict's link with the address the request came to, never "{base_url}"."""
    c = env["client"]
    g = c.get("/api/why/34/86", params={"e": 9686953}).json()
    assert g["result"]["link"] == "http://testserver/why/34/86?e=9686953"
    p = c.post("/api/why/34/86", params={"e": 9686953}).json()
    assert p["status"] == "done" and p["result"]["link"] == "http://testserver/why/34/86?e=9686953"
    h = c.get("/api/why/34/86", params={"e": 9686953}, headers={"x-forwarded-proto": "https", "host": "yuma.example"}).json()
    assert h["result"]["link"] == "https://yuma.example/why/34/86?e=9686953"
    assert "{base_url}" not in json.dumps(g) + json.dumps(p) + json.dumps(h)


def test_api_why_without_a_verdict_says_to_post(env):
    """No stored verdict: status "none", the exact POST address, no pay series blob."""
    r = env["client"].get("/api/why/34/12", params={"e": 9686953})
    assert r.status_code == 200
    j = r.json()
    assert j["status"] == "none" and j["post"] == "http://testserver/api/why/34/12?e=9686953"
    assert "series" not in j and "POST http://testserver/api/why/34/12?e=9686953" in j["message"]
    assert len(r.content) < 1000


def test_engines_counts_the_subnets_behind_bundled_verdicts(env):
    # an earlier test may have removed a stored verdict from this module's data folder: count what is there now
    fs = sorted((env["data"] / "whys").glob("*.json"))
    nets = sorted({int(p.name.split("_")[0]) for p in fs})
    assert fs and 50 in nets
    e = env["client"].get("/api/engines").json()
    assert e["bundled_verdicts"] == len(fs) and e["bundled_verdict_subnets"] == len(nets) and e["bundled_verdict_netuids"] == nets


def test_validator_issue_md_has_dividend_columns():
    """A validator's issue markdown: no "weight on you" column or line (a validator's weight on its own UID is no part
    of its dividends); its stake E1 -> E2 and the dividends each undone input gives back instead."""
    from yumareplay import verdict as V
    res = {"netuid": 1, "uid": 253, "role": "validator", "query": {"who": "253"}, "verdict": {"text": "t"},
           "pay": {"metric": "dividends", "E1": {"block": 10, "chain_u16": 6365}, "E2": {"block": 20, "chain_u16": 5294}},
           "singles": [{"input": ["row", 252], "hotkey": "5HbNZ77cXQXbUjXG3YLVBGk6N4WbtKtGQYAWLXd2aWa8fqGe",
                        "stake_share_E1": 0.7662951548, "stake_share_E2": 0.7663146774, "u16": 6133, "rao": 3798639348,
                        "restored": 0.78338}],
           "attribution": [{"validator": 252, "hotkey": "5HbNZ77cXQXbUjXG3YLVBGk6N4WbtKtGQYAWLXd2aWa8fqGe", "row_change_block": 9664304,
                            "w_on_uid_u16_before_after": [0, 0], "row_sum_before_after": [128631, 128687], "kind": "reveal"},
                           {"validator": 253, "hotkey": "5CUbyC2Ez7tWYYmnFSSwjqkw26dFNo9cXH8YmcxBSfxi2XSG", "row_change_block": 9664304,
                            "w_on_uid_u16_before_after": [0, 0], "row_sum_before_after": [1, 1], "kind": "reveal"}],
           "checks": [], "reproduce": "yuma why 253 --netuid 1 --epoch 20", "link": "{base_url}/why/1/253?e=20"}
    md = V.to_markdown(res, "https://site.example")
    assert "Weight on you" not in md and "weight on you" not in md and "0 -> 0" not in md
    assert "| Input undone | Hotkey | Active stake E1 -> E2 | Restored | Dividends (u16) | rao |" in md
    assert "| weights of UID 252 | 5HbNZ7…fqGe | 76.6% -> 76.6% | **78.3%** | 6,133 | 3,798,639,348 |" in md
    assert "- your own row (5CUbyC…2XSG): row changed at block 9,664,304 (reveal)" in md
    assert "Full trace: https://site.example/why/1/253?e=20" in md
    # a miner's issue keeps its weight-on-you column
    mres = {**res, "role": "miner", "pay": {}, "singles": [{**res["singles"][0], "w_uid_E1": 0.2, "w_uid_E2": 0.0}]}
    assert "Weight on you E1 -> E2" in V.to_markdown(mres, "x")


def test_copy_issue_confirms_and_falls_back():
    """"Copy as GitHub issue" says "Copied" on the button and in a toast; when the clipboard is refused (headless tab)
    it shows the markdown in a selected text box instead of failing silently."""
    js = (HERE.parent / "static" / "why" / "why.js").read_text()
    body = js[js.index("async function copyIssue"):js.index("// ---------------------------------------------------------------- pages")]
    assert 'done("Copied")' in body and 'toast("Copied' in body
    assert "navigator.clipboard.writeText(md)" in body and "catch (_)" in body
    assert "<textarea readonly" in body and "ta.select()" in body
    assert '$("#copy-md").onclick = () => copyIssue(res, $("#copy-md"))' in js


def test_one_drop_rule_everywhere():
    """One drop definition: the engine's texts, the CLI help, /drops, the API and the README all say DROP_RULE; no
    other threshold is named."""
    import re
    from yumareplay import why as W, whycli, whyweb
    assert whycli.DROP_RULE == W.DROP_RULE
    with pytest.raises(SystemExit) as ex:   # the help names the rule (argparse needs its % doubled)
        whycli.main(["why", "-h"])
    assert ex.value.code == 0
    root = HERE.parent
    js = (root / "static" / "why" / "why.js").read_text()
    assert W.DROP_RULE in js and W.DROP_RULE in (root / "README.md").read_text()
    for f in ("yumareplay/why.py", "yumareplay/whyweb.py", "static/why/why.js", "README.md"):
        t = (root / f).read_text()
        assert not re.search(r"(?:fall|drop) (?:by|of) (?:5|10)\.0% or more", t.replace("[\\d.]+%", "")), f
    assert "no drop (" + W.DROP_RULE in W.search_text("blocks 1..2", [], None, None, 5, 5, [[1, 5], [2, 5]])
    old = "its stored incentive did not fall by 10.0% or more from one epoch to the next (510 epochs read); 4 other falls of 5.0% or more"
    assert whyweb.one_rule(old) == f"no drop in its stored incentive ({W.DROP_RULE}) (510 epochs read)"


# ---- build 15
def test_stored_validator_answer_under_an_incentive_drop_is_asked_again(env, monkeypatch):
    """Fix 1: a validator answer with no dividends drop, saved for an epoch where /drops lists an incentive drop, is
    stale: the page runs the question again and the engine explains the incentive drop."""
    ww = env["ww"]
    r = {"role": "validator", "verdict": {"class": "validator_no_dividends"}, "epochs": {"E1": None, "E2": 9707074},
         "query": {"from_resolved": 9656907, "to_resolved": 9707307, "epoch": None}}
    monkeypatch.setattr(ww.INDEX, "drops_for", lambda n, u: [{"E2": 9707074}] if (n, u) == (73, 58) else [])
    assert ww._missed_incentive_drop(r, 73, 58)
    assert not ww._missed_incentive_drop(r, 73, 59)
    assert not ww._missed_incentive_drop({**r, "verdict": {"class": "validator_dividends_weights"}}, 73, 58)
    routed = {"role": "miner", "role_facts": {"routed": "incentive_drop"}, "uid": 58,
              "who_weights": {"top_validators": [{"uid": 58, "stake_share": 0.2}]}}
    assert not ww._stale_miner_answer(routed)


def test_list_lines_say_when_a_restore_overshoots():
    """Fix 4: a list row never says "brings back 201.6%" bare."""
    from yumareplay import whyweb as WW
    r = {"verdict": {"class": "validator_weights_set"}, "uid": 138, "singles": [{"input": ["row", 3], "restored": 0.3}],
         "minimal_set": {"steps": [{"input": ["row", 3], "restored": 0.3}, {"input": ["row", 18], "restored": 2.016}],
                         "restored": 2.016}}
    line = WW.short_line(r)
    assert "brings it all back (and more: 201.6%)" in line
    assert "more than the drop" not in line
    assert WW.brings_back(0.936) == "brings back 93.6%"


def test_cause_label_is_not_tabs_and_headers_do_not_break_words():
    """Fixes 5 and 8: the You / Them / Subnet / Chain row is a static label; table headers wrap only between words."""
    from yumareplay import whyweb as WW
    js = (WW.STATIC / "why" / "why.js").read_text()
    css = (WW.STATIC / "why" / "why.css").read_text()
    assert 'class="side" role="note"' in js and 'role="img"' not in js and "aria-current" not in js.split("function sideHtml")[1].split("function ")[0]
    assert ".side span{font:600 .95rem/1 var(--sans);padding:9px 14px;border-radius:999px" not in css
    assert ".t th{overflow-wrap:normal;word-break:normal;hyphens:none}" in css and ".t td,.t th{overflow-wrap:anywhere}" not in css


def test_fake_hotkey_is_named_a_bad_hotkey(env):
    """Fix 9: "5Fakehotkey123" is a bad SS58 hotkey, not "the numbers 5, 123"."""
    r = env["client"].get("/api/lookup", params={"q": "5Fakehotkey123"})
    assert r.status_code == 400
    d = r.json()["detail"]
    assert d.startswith('"5Fakehotkey123" is not a valid hotkey (bad SS58 address') and "numbers" not in d


def test_every_verdict_class_has_what_you_can_do():
    """Fix 10: one plain line per verdict class."""
    from yumareplay import why as W
    classes = ["validator_weights", "validator_weights_set", "nobody_weights_you", "consensus_clipped", "weights_masked",
               "commit_reveal_mask", "self_weight", "hyperparameter", "runtime", "unexplained", "no_drop", "validator_steady",
               "validator_no_dividends", "validator_dividends_set", "ghost_commit_validator", "deregistered", "activity_cutoff"]
    for c in classes:
        inp = ["hyper", "Kappa"] if c == "hyperparameter" else ["row", 135]
        t = W.what_to_do({"uid": 7, "verdict": {"class": c, "text": ""}, "epochs": {"E2": 100}, "singles": [{"input": inp}],
                          "attribution": [{"validator": 135, "row_change_block": 90}]})
        assert t and len(t) < 200, c
    t = W.what_to_do({"uid": 7, "verdict": {"class": "validator_weights"}, "singles": [{"input": ["row", 135]}],
                      "attribution": [{"validator": 135, "row_change_block": 90, "moved_at": {"block": 88}}]})
    assert t == "Ask validator UID 135's owner why its weights on you changed at block 88, or check whether your miner's answers changed then."
    js = (Path(W.__file__).parents[1] / "static" / "why" / "why.js").read_text()
    assert "What you can do:" in js


def test_pay_in_alpha_only_when_exact(env):
    """Fix 11: alpha per epoch from the chain's paid emission, per day from the epoch spacing; skipped otherwise."""
    ww = env["ww"]
    r = {"netuid": 34, "pay": {"E1": {"chain_rao": 125_460_700_338}, "E2": {"chain_rao": 0}}, "epochs": {"E1": 9686593, "E2": 9686953}}
    a = ww.pay_alpha(r)
    assert a["blocks_per_epoch"] == 360 and a["epochs_per_day"] == 20
    assert abs(a["E1_alpha_per_epoch"] - 125.460700338) < 1e-9 and abs(a["E1_alpha_per_day"] - 2509.21400676) < 1e-6
    assert ww.pay_alpha({**r, "pay": {"E1": {"chain_rao": None}, "E2": {"chain_rao": 0}}}) is None
    assert ww.pay_alpha({**r, "pay": {**r["pay"], "metric": "dividends"}}) is None


def test_replay_headline_says_what_it_does_and_is_out_of_the_nav(env):
    """Fix 12: /replay promises the epoch math now, not a forecast; the main nav no longer links it."""
    c = env["client"]
    t = c.get("/replay").text
    assert "The epoch math for a subnet, right&nbsp;now." in t and "before it costs you dividends" not in t
    assert "It is not a forecast" in t
    for p in ("/", "/drops", "/why/34/86"):
        assert 'href="/replay"' not in c.get(p).text
    css = (env["ww"].STATIC / "style.css").read_text()
    assert ".wrap{max-width:820px;padding:0 22px}" in css


def test_validator_hotkey_without_drops_is_labelled(env, monkeypatch):
    """Fix 6: a validator hotkey on several subnets with no incentive drop says the index holds incentive only."""
    ww = env["ww"]
    hk = env["hks"][86]
    monkeypatch.setattr(ww.HEAD, "hotkey_uids", lambda a: {"head": 9687000, "uids": [[34, 86, 1], [34, 87, 1]]})
    monkeypatch.setattr(ww.HEAD, "roles_many", lambda nets: {34: {"permit": [True] * 256, "stake_weight": [100] * 256,
                                                                  "dividends": [5] * 256, "incentive": [0] * 256}})
    monkeypatch.setattr(ww.HEAD, "uid_holder", lambda n, u: None)
    r = env["client"].get("/api/lookup", params={"q": hk}).json()
    m = {x["uid"]: x for x in r["matches"]}
    assert m[87]["role"] == "validator" and m[87]["no_drop_text"] == "no incentive drop (dividends not indexed: open the subnet to check)"
    assert m[86]["drops"] and "no_drop_text" not in m[86]



# ---- build 16: the final judges' findings
ROOT16 = Path(__file__).resolve().parents[1]


def test_readme_and_api_state_the_weight_history_baseline_openly():
    """Fix 1: the README and the API description say a plain top-k weight-history heuristic restores 94.1% against the
    replay's 94.5% (CI of the difference includes 0), and where the replay adds what weight history cannot, every
    number from numbers.json."""
    from yumareplay import web
    n = json.loads((ROOT16 / "numbers.json").read_text())
    b, c = n["baseline"], n["whys"]["classes"]
    readme = (ROOT16 / "README.md").read_text()
    para = next(p for p in readme.split("\n") if p.startswith("**Honest baseline**"))
    lo, hi = b["topk_ci95_diff_pp"]
    assert lo < 0 < hi
    for s in (f"{b['not_single_cause']} of {b['n']}", f"{b['not_single_cause_mean_single_pct']}%", f"{b['multi_mean_set_restored_pct']}%",
              f"{b['topk_heuristic_restored_pct']}%", f"95% CI of {lo} to {hi}, which includes 0", f"{b['multi_reached_90']} of those",
              f"{c['commit_reveal_mask']} commit-reveal mask", f"{c['consensus_clipped']} consensus clipping",
              f"{c['ghost_commit_validator']} ghost commits", "checked against the chain", "interchangeable sets at kappa"):
        assert s in para, s
    d = web.DESCRIPTION
    assert f"{b['topk_heuristic_restored_pct']}% from a plain top-k weight-history heuristic" in d
    assert f"95% CI {lo} to {hi}: it includes 0" in d
    assert f"commit-reveal masks ({c['commit_reveal_mask']} of {n['whys']['n']} stored verdicts)" in d


def test_list_rows_say_overshoot_and_nothing_in_plain_words():
    """Fix 2: a list row says "brings it all back (and more: 201.6%)", never "201.6%: more than the drop"; nothing
    brought back is said so."""
    from yumareplay import whyweb as WW
    assert WW.brings_back(2.016) == "brings it all back (and more: 201.6%)"
    assert WW.brings_back(1.0) == "brings back 100%"
    assert WW.brings_back(0.0) == "brings none of it back"
    r = {"verdict": {"class": "validator_weights"}, "uid": 9,
         "singles": [{"input": ["row", 4], "restored": 1.386, "stake_share_E2": 0.5}]}
    assert WW.short_line(r).endswith("undoing that alone brings it all back (and more: 138.6%).")
    import glob
    for f in glob.glob(str(ROOT16 / "data" / "whys" / "*.json")):
        line = WW.short_line(WW.present(json.loads(Path(f).read_text())))
        assert "more than the drop" not in line and "brings back 0%" not in line, (f, line)


def test_no_single_change_is_said_in_words_not_zero_percent():
    """Fix 3: "undoing any one change brings back at most 0%" and "more than their shares alone add up to (0.0%)"
    become "no single change brings any of it back; together they bring back X%"."""
    from yumareplay import why as W, whyweb as WW
    res = {"uid": 7, "role": "miner", "epochs": {"E1": 1, "E2": 2},
           "singles": [{"input": ["row", 1], "restored": 0.0}, {"input": ["row", 2], "restored": 0.0}],
           "minimal_set": {"reached": True, "restored": 0.97, "steps": [{"input": ["row", 1]}, {"input": ["row", 2]}]}}
    t = W.together_text(res)
    assert t == ("Why it takes 2: no single change brings any of it back; together they bring back 97.0%: they act "
                 "together, not one by one.")
    res["singles"][0]["restored"] = 0.3
    t = W.together_text(res)
    assert "UID 1 alone 30.0%; UID 2 alone nothing" in t and "more than the 30.0% their shares add up to alone" in t
    assert "(0.0%)" not in t
    assert W.best_alone_words(0.0) == "no single change brings any of it back"
    stored = ("No single input explains the drop at epoch 2 (1 -> 0 u16): the best one alone restores 0.0%. Together 2 inputs "
              "restore 97.0%: Validator UID 1 revealed weights (alone 0.0%); Validator UID 2 revealed weights (alone 0.0%).")
    p = WW.plain_text(stored, {})
    assert "restores 0.0%" not in p and "(alone 0.0%)" not in p and "no single change brings any of it back" in p
    js = (ROOT16 / "static" / "why" / "why.js").read_text()
    assert "brings back at most" not in js and "No single change brings any of it back" in js


def test_progress_steps_follow_the_route_and_the_pin():
    """Fixes 4 and 5: no step claims the dividends route before the route is known; a pinned epoch is not read "at
    every epoch of blocks"."""
    src = (ROOT16 / "yumareplay" / "whyweb.py").read_text()
    assert "asking about its dividends, not miner incentive" not in src
    assert "Its dividends did not drop and its incentive did: explaining the incentive drop" in src
    assert 'Epoch pinned: reading the stored {what} at epoch {E:,} and the one before' in src


def test_same_block_reveal_is_placed_by_the_block_event_order():
    """Fix 6: a reveal in the epoch's own block is said to come before the epoch only when the block's events say so
    (SN1 block 9,672,421: the reveal event is #4, the epoch's emission event for SN1 #159)."""
    from yumareplay import why as W, whyweb as WW
    o = {"block": 9672421, "reveal_event": 4, "epoch_event": 159, "before_epoch": True}
    assert W.same_block_words(o) == "in the epoch's own block, before the epoch ran"
    assert W.same_block_words({**o, "before_epoch": False}).endswith("after the epoch ran")
    assert W.same_block_words(None) == ""
    r = {"attribution": [{"validator": 252, "moved_at": {"block": 9672421, "kind": "reveal", "epoch_order": o}}]}
    t = WW.plain_text("Validator UID 252 revealed weights at block 9,672,421 (update 2 of 2 between the epochs) that dropped you", r)
    assert "revealed weights at block 9,672,421 (in the epoch's own block, before the epoch ran; update 2 of 2" in t
    # every bundled same-block reveal was checked against its block's events
    import glob
    marks = [c["epoch_order"] for f in glob.glob(str(ROOT16 / "data" / "whys" / "*.json"))
             for a in json.loads(Path(f).read_text()).get("attribution") or []
             for c in (a.get("history") or {}).get("changes") or [] if c.get("epoch_order")]
    assert marks and all(m["reveal_event"] < m["epoch_event"] for m in marks if m["before_epoch"])


def test_a_100_percent_restore_names_its_rao_gap():
    """Fix 7: SN34 UID 86 restores 100% (55,704 u16) but 125,460,700,275 rao against the chain's 125,460,700,338:
    the page and text say 63 rao under; the miner budget is the same at both epochs."""
    from yumareplay import why as W, whyweb as WW
    assert W.rao_gap(125460700275, 125460700338, 1.0, 9686593) == ": 63 rao under epoch 9,686,593's pay, within the same u16"
    assert W.rao_gap(125460700338, 125460700338, 1.0, 9686593) == ""
    assert W.rao_gap(100, 200, 0.5, 1) == ""
    r = WW.present(json.loads((ROOT16 / "data" / "whys" / "34_86_9686953.json").read_text()))
    assert "125,460,700,275 rao: 63 rao under epoch 9,686,593's pay, within the same u16" in r["verdict"]["text"]
    mb = r["pay"]["miner_budget_rao"]
    assert mb["E1"] == mb["E2"] == 147600823680
    js = (ROOT16 / "static" / "why" / "why.js").read_text()
    assert "rounding" in js and "The miner budget is the same at both epochs" in js


def test_replay_page_shares_the_site_header_and_is_marked_secondary():
    """Fix 8: /replay has the same mark and nav as the other pages and says it is secondary."""
    html = (ROOT16 / "static" / "index.html").read_text()
    front = (ROOT16 / "static" / "why" / "front.html").read_text()
    nav = lambda h: h.split('aria-label="Pages">')[1].split("</nav>")[0].split()
    assert nav(html) == nav(front)
    assert "Secondary page" in html and "Epoch math (Python port" in html


def test_nobody_weights_you_names_the_axon_from_chain_storage():
    """Fix 10: SN50 UID 125's verdict reads its axon from chain storage (Axons) and says what it shows."""
    from yumareplay import why as W, whyweb as WW
    r = WW.present(json.loads((ROOT16 / "data" / "whys" / "50_125_9695577.json").read_text()))
    ax = r["axon"]
    assert ax["served"] and ax["block"] == 9683508 and ax["port"] == 8091 and ax["read_at"] == 9695577
    assert r["verdict"]["what_you_can_do"].startswith("Your axon was last served at block 9,683,508:")
    assert any(c["code"] == "axon" for c in r["checks"])
    assert W.axon_words({"read_at": 5, "served": False}).startswith("No axon is served for this hotkey")
    assert "validators cannot query you" in W.axon_words({"read_at": 5, "served": False})
