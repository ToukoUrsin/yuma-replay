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
            "hotkeys": {"34": hks}, "drops": [{"netuid": 34, "uid": 86, "E1": 9686593, "E2": 9686953, "u16_E1": 55704,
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
    assert r["series"]["u16"] == [55704, 0]
    # without ?e the newest indexed drop of this UID is used
    assert env["client"].get("/api/why/34/86").json()["status"] == "done"
    # a UID with no indexed drop (SN50 is not in the test index) still finds its verdict on file
    assert env["client"].get("/api/why/50/125").json()["result"]["verdict"]["class"] == "nobody_weights_you"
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
