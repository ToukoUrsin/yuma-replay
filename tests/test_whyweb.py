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
