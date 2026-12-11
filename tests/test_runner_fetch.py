"""Runner download for pip installs (yumareplay.native.ensure_runner) over a local file:// URL, and the phase-1 first read
of `yuma why` on a stub archive. No network."""
import gzip
import hashlib
import os
import subprocess
from pathlib import Path

import pytest

from yumareplay import native as N
from yumareplay import why as W

ASSETS = Path("/bulk2/runs/hackathons-pipeline/events/hackquest-2026-bittensor-global-hackathon/release-assets")


@pytest.fixture
def fetch_env(tmp_path, monkeypatch):
    assets, cache = tmp_path / "assets", tmp_path / "cache"
    assets.mkdir()
    monkeypatch.setattr(N, "BIN_DIR", tmp_path / "no-bin-dir")
    monkeypatch.setattr(N, "RUNNER_CACHE", cache)
    monkeypatch.setenv("YUMA_RUNNER_URL", assets.as_uri() + "/")
    monkeypatch.delenv("YUMA_NO_RUNNER_DOWNLOAD", raising=False)
    monkeypatch.setattr(N, "platform_problem", lambda *a: None)
    return assets, cache


def fake_release(assets: Path, tag: str, body: bytes, monkeypatch, corrupt: bool = False):
    gz = gzip.compress(body, mtime=0)
    name = f"replay-runner-{tag}-linux-x86_64.gz"
    (assets / name).write_bytes(gz)
    ent = {"spec": 999, "asset": name, "gz_sha256": hashlib.sha256(gz).hexdigest(), "gz_bytes": len(gz),
           "sha256": hashlib.sha256(body + (b"x" if corrupt else b"")).hexdigest(), "bytes": len(body)}
    monkeypatch.setattr(N, "runners_manifest", lambda: {"base_url": "https://invalid.example/", "min_glibc": "2.39",
                                                       "runners": {tag: ent}})
    return ent


def test_download_verify_cache(fetch_env, monkeypatch):
    assets, cache = fetch_env
    body = b"#!/bin/sh\necho runner-ok\n"
    fake_release(assets, "v999", body, monkeypatch)
    p = N.ensure_runner("v999", log=lambda m: None)
    assert p == cache / "v999" / "replay-runner" and p.read_bytes() == body and os.access(p, os.X_OK)
    assert N.runner_path("v999") == p
    for f in assets.iterdir():  # cached now: no second download
        f.unlink()
    assert N.ensure_runner("v999", log=lambda m: None) == p
    assert not [f for f in p.parent.iterdir() if f.name.endswith(".part")]


def test_sha_mismatch_leaves_nothing(fetch_env, monkeypatch):
    assets, cache = fetch_env
    fake_release(assets, "v999", b"binary", monkeypatch, corrupt=True)
    with pytest.raises(N.RunnerUnavailable, match="sha256"):
        N.ensure_runner("v999", log=lambda m: None)
    assert not (cache / "v999" / "replay-runner").exists()
    assert not list((cache / "v999").iterdir())


def test_missing_asset_and_unknown_tag(fetch_env, monkeypatch):
    assets, _ = fetch_env
    fake_release(assets, "v999", b"binary", monkeypatch)
    for f in assets.iterdir():
        f.unlink()
    with pytest.raises(N.RunnerUnavailable, match="download of file:"):
        N.ensure_runner("v999", log=lambda m: None)
    with pytest.raises(N.RunnerUnavailable, match="no prebuilt runner"):
        N.ensure_runner("v123", log=lambda m: None)


def test_platform_gate(fetch_env, monkeypatch):
    assets, _ = fetch_env
    fake_release(assets, "v999", b"binary", monkeypatch)
    monkeypatch.setattr(N, "platform_problem", lambda *a: "prebuilt runners are linux x86_64 only; this is darwin arm64")
    with pytest.raises(N.RunnerUnavailable, match="linux x86_64 only"):
        N.ensure_runner("v999", log=lambda m: None)


def test_manifest_matches_spec_tags():
    m = N.runners_manifest()
    assert m["runners"], "native/runners.json missing"
    tags = N.spec_tags()["tags"]
    for tag, r in m["runners"].items():
        assert r["asset"] == f"replay-runner-{tag}-linux-x86_64.gz"
        t = tags.get(str(r["spec"]))
        assert (t["tag"] if isinstance(t, dict) else t) == tag
        assert len(r["sha256"]) == len(r["gz_sha256"]) == 64


@pytest.mark.skipif(not (ASSETS / "replay-runner-v502-linux-x86_64.gz").exists(), reason="release assets not on this machine")
def test_real_v502_asset_downloads_and_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(N, "BIN_DIR", tmp_path / "none")
    monkeypatch.setattr(N, "RUNNER_CACHE", tmp_path / "cache")
    monkeypatch.setenv("YUMA_RUNNER_URL", ASSETS.as_uri())
    if N.platform_problem():
        pytest.skip(N.platform_problem())
    p = N.ensure_runner("v502", log=lambda m: None)
    assert hashlib.sha256(p.read_bytes()).hexdigest() == N.runners_manifest()["runners"]["v502"]["sha256"]
    r = subprocess.run([str(p), N.TEST_NAME, "--exact"], capture_output=True, text=True, timeout=60,
                       env={k: v for k, v in os.environ.items() if not k.startswith("REPLAY_")})
    assert r.returncode == 0, r.stdout[-500:]


class StubArch:
    """Storage for one subnet at three epoch blocks: validators 0 (60% stake weight) and 1 (40%); UID 5 is the miner."""
    stats = {}

    def __init__(self):
        self.sw = [39321, 26214, 0, 0, 0, 0]
        self.rows = {100: {0: [[5, 30000], [4, 30000]], 1: [[5, 10000], [3, 10000]]},
                     200: {0: [[4, 60000]], 1: [[5, 10000], [3, 10000]]}}
        self.inc = {100: [0, 0, 0, 0, 0, 20000], 200: [0, 0, 0, 0, 0, 4000]}

    def vec(self, item, params, block):
        return {"StakeWeight": self.sw, "ValidatorPermit": [1, 1, 0, 0, 0, 0]}[item]

    def storage_map(self, item, params, block):
        assert item == "Weights"
        return [[k, v] for k, v in self.rows[block].items()]

    def incentive(self, netuid, block):
        return self.inc[block]


def test_first_read_names_candidate():
    w = W.Why(7, "5", arch=StubArch())
    w.check("a", "pass", "UID 5 has had hotkey 5Abc from block 1 to 200.")
    f = w.first_read(5, "5Abc", 200, (100, 200), {"from": 1, "to": 200}, __import__("time").time())
    assert f["phase"] == 1 and f["label"] == "first read, proof running"
    assert f["who_weights"]["weighting"] == [1]
    assert f["drop"] == {"E1": 100, "E2": 200, "u16_E1": 20000, "u16_E2": 4000}
    c = f["candidate"]
    assert c["uid"] == 0 and c["w_E1"] == pytest.approx(0.5) and c["w_E2"] == 0
    assert any("Weight-history candidate: validator UID 0" in x for x in f["lines"])
    assert f["checks"][0]["code"] == "a"


def test_first_read_nobody_weights():
    a = StubArch()
    a.rows[200] = {0: [[4, 60000]], 1: [[3, 10000]]}
    f = W.Why(7, "5", arch=a).first_read(5, "5Abc", 200, None, {"from": 1, "to": 200, "u16_from": 0, "u16_to": 0}, 0.0)
    assert f["who_weights"]["weighting"] == [] and f["lines"][0].startswith("Nobody weights you in storage")
    assert "candidate" not in f


def test_engine_falls_back_loudly_without_runner(monkeypatch, tmp_path):
    monkeypatch.setattr(N, "BIN_DIR", tmp_path / "none")
    monkeypatch.setattr(N, "RUNNER_CACHE", tmp_path / "cache")
    monkeypatch.setenv("YUMA_RUNNER_URL", (tmp_path / "empty").as_uri())

    class A:
        def spec(self, b): return 502
    w = W.Why(7, "5", arch=A())
    kind, spec, tag, has = w.engine_for(1000)
    assert (kind, tag, has) == ("python", "v502", False)
    assert w.fallback_reason


@pytest.mark.skipif(not (ASSETS / "replay-runner-v499-linux-x86_64.gz").exists(), reason="release assets not on this machine")
def test_why_fetches_runner_over_file_url_and_replays_native(tmp_path, monkeypatch):
    """A pip install has no bin dir: `yuma why` fetches v499 from the (local file://) release, checks its sha256 and
    proves SN34 UID 86 in subtensor's own epoch, every replay run through the downloaded runner (no memo)."""
    import shutil
    from yumareplay.whydata import Archive
    fix = Path(__file__).parent / "fixtures" / "why" / "cache"
    if not fix.exists():
        pytest.skip("why fixture cache missing")
    if N.platform_problem():
        pytest.skip(N.platform_problem())
    shutil.copytree(fix, tmp_path / "c")
    monkeypatch.setattr(N, "BIN_DIR", tmp_path / "none")
    monkeypatch.setattr(N, "RUNNER_CACHE", tmp_path / "runners")
    monkeypatch.setenv("YUMA_RUNNER_URL", ASSETS.as_uri())
    monkeypatch.setenv("YUMA_WHY_NO_MEMO", "1")
    firsts = []
    r = W.why(34, "86", 9686000, 9687300, "auto", Archive(root=tmp_path / "c", offline=True), on_first=firsts.append)
    assert (tmp_path / "runners" / "v499" / "replay-runner").exists()
    assert r["engine"]["kind"] == "native" and r["engine"]["tag_E2"] == "v499" and "FALLBACK" not in r["engine"]["label"]
    assert r["match"]["E2"]["exact"] and r["minimal_set"]["steps"][0]["u16"] == 55704
    assert len(firsts) == 1 and firsts[0]["phase"] == 1 and r["first_read"] is firsts[0]
