"""Offline tests of `yuma why` on validator UIDs: the question is their dividends, not miner incentive.

Real finney cases, every archive read, native dump and replay output cached under tests/fixtures/why/cache:
  SN64 UID 252: the subnet's largest validator (28.4% of stake). Earlier the page told it "nobody weights you".
  SN43 UID 217: dividends 1,624 -> 944 u16; validator UID 20 (93.9% of stake) revealed new weights (87.8% alone), with the
  validator's own bond row 100.3% together.
  SN2 UID 124: dividends 12,003 -> 6,896 u16 at epoch 9,695,265 (found by a scan of permit UIDs whose stored Dividends
  fell 30%+ from one epoch to the next); its own commit-reveal reveal at block 9,694,912 explains it.
"""
import json
import shutil
from pathlib import Path

import pytest

from yumareplay import native as N
from yumareplay import verdict as V
from yumareplay import why as W
from yumareplay.whydata import Archive

FIX = Path(__file__).parent / "fixtures" / "why" / "cache"


@pytest.fixture(scope="module")
def arch(tmp_path_factory):
    if not (FIX / "native" / "2_9695265.json.gz").exists():
        pytest.skip("validator fixtures missing")
    root = tmp_path_factory.mktemp("whyvcache")
    shutil.copytree(FIX, root, dirs_exist_ok=True)
    return Archive(root=root, offline=True)


def need_runner(tag):
    if not N.runner_path(tag).exists():
        pytest.skip(f"native runner {tag} not built here")


def test_sn64_uid252_is_asked_as_a_validator(arch):
    need_runner("v502")
    r = W.why(64, "252", 9645976, 9696376, "auto", arch)
    assert r["role"] == "validator"
    assert r["verdict"]["class"] == "validator_steady"
    assert "nobody weights" not in r["verdict"]["text"].lower()
    assert "who_weights" not in r
    assert r["match"]["E2"]["exact"]
    me = r["validator"]["E2"]
    assert me["permit"] and me["active"] and me["dividends_u16"] == 18581 and me["vtrust_u16"] == 65534
    assert abs(me["stake_share"] - 0.2836) < 0.001
    assert r["pay"]["E2"]["chain_u16"] == 18581
    codes = {c["code"]: c["status"] for c in r["checks"]}
    assert codes["v-active"] == "pass" and "c" not in codes
    # the registration check names a real window: since registration, not the search window
    assert "since it registered at block 7,847,108" in r["checks"][0]["text"]


def test_sn2_uid124_dividend_drop_own_reveal(arch):
    need_runner("v502"); need_runner("v501")
    r = W.why(2, "124", 9695264, 9695265, "auto", arch)
    assert r["role"] == "validator"
    assert r["epochs"] == {"E1": 9694905, "E2": 9695265}
    for e in ("E1", "E2"):  # runtime upgrade v501 -> v502 between the two epochs; both replays byte-exact
        assert r["match"][e]["exact"] and r["match"][e]["vectors_equal"] == r["match"][e]["vectors_total"]
    assert r["pay"]["replay"]["E1_u16"] == 12003 and r["pay"]["replay"]["E2_u16"] == 6896
    assert r["pay"]["E1"]["chain_u16"] == 12003 and r["pay"]["E2"]["chain_u16"] == 6896
    assert r["verdict"]["class"] == "validator_dividends_weights" and r["verdict"]["side"] == "you"
    top = r["singles"][0]
    assert top["input"] == ["row", 124] and top["u16"] == 14348
    a = r["attribution"][0]
    assert a["validator"] == 124 and a["row_change_block"] == 9694912 and a["kind"] == "reveal"
    assert [c["commit_block"] for c in a["commits_consumed"]] == [9694512]
    assert "w_uid_E1" not in top  # a validator's weight on itself is no part of its dividends
    md = V.to_markdown(r, "https://example")
    assert "Dividends (validator UID)" in md and "12,003 -> 6,896" in md


def test_sn43_uid217_needs_another_validator_and_own_bonds(arch):
    need_runner("v502")
    r = W.why(43, "217", 9696303, 9696304, "auto", arch)
    assert r["role"] == "validator" and r["epochs"] == {"E1": 9695944, "E2": 9696304}
    assert r["match"]["E1"]["exact"] and r["match"]["E2"]["exact"]
    assert r["verdict"]["class"] == "validator_dividends_set"
    ms = r["minimal_set"]
    assert [s["input"] for s in ms["steps"]] == [["row", 20], ["bonds", 217]] and ms["restored"] >= 0.9
    assert r["singles"][0]["input"] == ["row", 20] and 0.87 < r["singles"][0]["restored"] < 0.88
    v = {c["code"]: c for c in r["checks"]}["v-trust"]
    assert v["status"] == "fail" and "80.0%" in v["text"]


def test_bundled_validator_verdicts_load_first():
    from yumareplay import whyweb as WW
    r = WW.find_result(64, 252, 9696283)
    assert r is not None and r.get("role") == "validator"
    # without an epoch the page asks about the newest blocks: an old bundled verdict is not the default answer
    # unless the default search lands on its epoch (the index holds miner incentive; a validator's search runs as a job)
    d = WW.find_result(64, 252, None)
    assert d is None or d["epochs"]["E2"] == (d.get("search") or {}).get("drop", {}).get("E2")
    stale = {"uid": 5, "who_weights": {"top_validators": [{"uid": 5, "stake_share": 0.2}]}}
    assert WW._stale_miner_answer(stale) and not WW._stale_miner_answer({**stale, "role": "validator"})


def test_tiny_weights_are_not_not_the_cause():
    w = W.Why(1, "7")
    view = {"validators": [
        {"uid": 1, "hotkey": "a", "stake_share": 0.9, "n_weighted": 10, "w_raw_on_uid": 1e-5, "w_on_uid": 1e-5, "last_update": 1,
         "active": True, "outdated_on_uid": False, "clipped_on_uid": 0.0},
        {"uid": 2, "hotkey": "b", "stake_share": 0.1, "n_weighted": 10, "w_raw_on_uid": 0.2, "w_on_uid": 0.2, "last_update": 1,
         "active": True, "outdated_on_uid": False, "clipped_on_uid": 0.0}],
        "consensus_uid": 0.01, "kappa": 0.5, "src": {}}
    cls, _, facts = w.who_weights(view, 7, 100)
    c = w.res["checks"][-1]
    assert cls is None and c["status"] == "info" and "90.0% of that stake" in c["text"]
