"""Offline tests of `yuma why` (yumareplay.why) on five real cases, from a cached archive under tests/fixtures/why/cache.

The cache holds every archive read, native dump and replay output the five questions need, so no test touches the network.
Native cases need the subtensor runner for that runtime (W/native-bin/<tag>/replay-runner, or YUMA_NATIVE_BIN_DIR); they
are skipped when it is missing. With YUMA_WHY_TEST_NO_MEMO=1 the SN34 native test re-runs every replay through the runner.
"""
import os
import shutil
from pathlib import Path

import pytest

from yumareplay import native as N
from yumareplay import why as W
from yumareplay.whydata import Archive, CacheMiss
from yumareplay import verdict as V

FIX = Path(__file__).parent / "fixtures" / "why" / "cache"


@pytest.fixture(scope="module")
def arch(tmp_path_factory):
    if not FIX.exists():
        pytest.skip("why fixture cache missing")
    root = tmp_path_factory.mktemp("whycache")
    shutil.copytree(FIX, root, dirs_exist_ok=True)
    return Archive(root=root, offline=True)


def need_runner(tag):
    if not N.runner_path(tag).exists():
        pytest.skip(f"native runner {tag} not built here")


def ask(arch, netuid, who, frm, to, engine="auto"):
    return W.why(netuid, str(who), frm, to, engine, arch)


def test_sn34_uid86_single_reveal_native(arch):
    need_runner("v499")
    r = ask(arch, 34, 86, 9686000, 9687300)
    assert r["engine"]["kind"] == "native" and r["engine"]["tag_E2"] == "v499"
    assert r["epochs"] == {"E1": 9686593, "E2": 9686953}
    for e in ("E1", "E2"):
        m = r["match"][e]
        assert m["exact"] and m["uids_equal"] == m["uids"] == 256 and m["vectors_equal"] == m["vectors_total"]
    assert r["verdict"]["class"] == "validator_weights"
    ms = r["minimal_set"]
    assert ms["size"] == 1 and ms["steps"][0]["input"] == ["row", 135]
    assert ms["steps"][0]["u16"] == 55704 and ms["restored"] == 1.0
    a = r["attribution"][0]
    assert a["validator"] == 135 and a["row_change_block"] == 9686602 and a["kind"] == "reveal"
    assert [c["commit_block"] for c in a["commits_consumed"]] == [9686295, 9686396, 9686497]
    assert not a["ghost_check"]["is_ghost"]
    assert r["weight_history_reading"]["same_as_replay_top"] is True
    assert "blame" not in r["verdict"]["text"].lower()
    assert "Validator UID 135 (91.3% of stake) revealed weights at block 9,686,602" in r["verdict"]["text"]


def test_sn34_uid86_python_engine(arch):
    r = ask(arch, 34, 86, 9686000, 9687300, engine="python")
    assert r["engine"]["kind"] == "python"
    assert r["match"]["E2"]["uids_equal"] == r["match"]["E2"]["uids"] == 256
    assert r["minimal_set"]["steps"][0]["input"] == ["row", 135] and r["minimal_set"]["size"] == 1
    assert r["attribution"][0]["row_change_block"] == 9686602


def test_sn17_uid43_needs_two_validators(arch):
    need_runner("v498")
    r = ask(arch, 17, 43, 9654500, 9655000)
    assert r["epochs"]["E2"] == 9654930 and r["match"]["E2"]["exact"]
    assert r["verdict"]["class"] == "validator_weights_set"
    ms = r["minimal_set"]
    assert ms["size"] == 2 and ms["restored"] >= 0.9
    rows = [s["input"][1] for s in ms["steps"]]
    assert rows[0] == 251 and rows[1] in (2, 42, 199, 230)
    # each alone restores nothing
    single = {tuple(s["input"]): s["restored"] for s in r["singles"]}
    assert single[("row", 251)] == 0 and single[("row", rows[1])] == 0
    alts = {a["input"][1] for a in ms["last_step_alternatives"]}
    assert rows[1] not in alts and alts <= {2, 42, 199, 230}


def test_sn9_uid171_five_validators(arch):
    need_runner("v498")
    r = ask(arch, 9, 171, 9679300, 9679800)
    assert r["epochs"] == {"E1": 9679418, "E2": 9679778}
    assert r["match"]["E1"]["exact"] and r["match"]["E2"]["exact"]
    ms = r["minimal_set"]
    assert ms["size"] == 5 and abs(ms["restored"] - 0.988163) < 1e-6
    assert [s["input"][1] for s in ms["steps"]] == [254, 22, 40, 236, 76]
    kinds = {a["validator"]: a["kind"] for a in r["attribution"]}
    assert kinds[22] == "set_weights" and r["attribution"][1]["extrinsics"] == ["9679772-8"]
    # UID 254's hotkey also validates on SN16; its SN16 reveal in the same block must not be attributed here
    assert kinds[254] == "set_weights" and r["attribution"][0]["extrinsics"] == ["9679767-25"]


def test_sn50_uid125_nobody_weights_you(arch):
    need_runner("v502")
    r = ask(arch, 50, 125, None, 9695792)
    assert r["verdict"]["class"] == "nobody_weights_you"
    ww = r["who_weights"]
    assert ww["stake_weighting_uid"] == 0 and ww["validators_weighting_uid"] == []
    assert ww["top_validators"][0]["uid"] == 1 and ww["top_validators"][0]["n_weighted"] == 148
    assert all(not h["weighted_you_at"] for h in ww["history"].values())
    assert r["match"]["E2"]["exact"]


def test_sn83_uid154_consensus_clipped(arch):
    need_runner("v501")
    r = ask(arch, 83, 154, 9694500, 9695184)
    assert r["verdict"]["class"] == "consensus_clipped"
    ww = r["who_weights"]
    assert ww["validators_weighting_uid"] == [233] and ww["consensus_uid"] == 0
    assert ww["src"]["clipped"].startswith("run_epoch.rs:") and ww["src"]["consensus"].startswith("run_epoch.rs:")
    assert "run_epoch.rs:" in r["verdict"]["text"]


def test_outputs_markdown_and_json(arch):
    need_runner("v499")
    r = ask(arch, 34, 86, 9686000, 9687300)
    md = V.to_markdown(r, "https://example.test")
    assert "https://example.test/why/34/86?e=9686953" in md
    assert "yuma why 86 --netuid 34 --from 9686000 --to 9687300" in md
    assert "256/256" in md
    j = V.to_json(r)
    assert '"schema": "yuma-why/1"' in j


def test_offline_cache_miss_is_explicit(arch):
    with pytest.raises(CacheMiss):
        arch.storage("Kappa", [34], 1)


@pytest.mark.skipif(not os.environ.get("YUMA_WHY_TEST_NO_MEMO"), reason="set YUMA_WHY_TEST_NO_MEMO=1 to re-run replays")
def test_sn34_native_replays_without_memo(arch, monkeypatch):
    need_runner("v499")
    monkeypatch.setenv("YUMA_WHY_NO_MEMO", "1")
    r = ask(arch, 34, 86, 9686000, 9687300)
    assert r["match"]["E2"]["exact"] and r["minimal_set"]["steps"][0]["u16"] == 55704
