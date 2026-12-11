"""Verdict classes added in round 2, on real finney cases, offline from recorded archive reads.

- ghost commit by drand round inversion (validator side): SN54 UID 59 at epoch 9,690,173 and SN21 UID 64 at epoch
  9,692,366, the cases the s8 spike verified by block bisection and events.
- commit-reveal column mask: the mask condition on synthetic storage and on a real native dump (SN13 UID 170 at epoch
  9,697,774), and the verdict wording from a trace-shaped view.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from yumareplay import crmask, why as W
from yumareplay import native as N
from yumareplay.whydata import Archive

FIX = Path(__file__).parent / "fixtures" / "why"


@pytest.fixture()
def ghost_arch(tmp_path):
    import shutil
    root = tmp_path / "ghost"
    shutil.copytree(FIX / "ghost", root)
    return Archive(root=root, offline=True)


@pytest.mark.parametrize("n,v,E,live,newest,older,at_new,at_old", [
    (54, 59, 9690173, 4, 9688298, 9688020, 9689818, 9689822),
    (21, 64, 9692366, 2, 9691920, 9691706, 9692012, 9692014),
])
def test_ghost_commit_round_inversion(ghost_arch, n, v, E, live, newest, older, at_new, at_old):
    hk = ghost_arch.storage("Keys", [n, v], E)
    g = W.ghost_for_validator(ghost_arch, n, v, hk, E)
    assert g["is_ghost"]
    h = g["ghosts"][-1]
    assert (h["newest_commit_block"], h["older_commit_block"]) == (newest, older)
    assert (h["revealed_newest_at"], h["overwritten_at"]) == (at_new, at_old)
    assert h["newest_row_live_blocks"] == live and h["newest_round"] < h["older_round"]
    assert h["newest_row_differs"] and g["row_at_epoch_from_older"]
    assert f"live for {live} blocks" in g["text"]


def _dump_with(commit_block, reg_new, lu_v):
    """A minimal 3-UID commit-reveal dump: UID 0 validator weights UIDs 1 and 2; UID 2 registered at reg_new."""
    items = {
        "TimelockedWeightCommits": {"prefix": "0x" + "11" * 32, "params": ["NetUidStorageIndex", "u64"], "hashers": ["Twox64Concat", "Twox64Concat"], "value": "x", "modifier": "Default"},
        "BlockAtRegistration": {"prefix": "0x" + "22" * 32, "params": ["NetUid", "u16"], "hashers": ["Identity", "Identity"], "value": "u64", "modifier": "Default"},
        "LastUpdate": {"prefix": "0x" + "33" * 32, "params": ["NetUidStorageIndex"], "hashers": ["Identity"], "value": "x", "modifier": "Default"},
        "Weights": {"prefix": "0x" + "44" * 32, "params": ["NetUidStorageIndex", "u16"], "hashers": ["Identity", "Identity"], "value": "x", "modifier": "Default"},
        "SubnetEpochIndex": {"prefix": "0x" + "55" * 32, "params": ["NetUid"], "hashers": ["Identity"], "value": "u64", "modifier": "Default"},
        "RevealPeriodEpochs": {"prefix": "0x" + "66" * 32, "params": ["NetUid"], "hashers": ["Identity"], "value": "u64", "modifier": "Default"},
    }
    hk0 = "aa" * 32
    d = {"netuid": 7, "epoch_block": 1000, "mech_idx": [7], "items": items, "hotkeys": [hk0, "bb" * 32, "cc" * 32],
         "flags": {"commit_reveal": True, "n": 3, "tempo": 360}, "kv": {}}
    k = lambda nm, p: N.storage_key(d, nm, p)  # dump kv keys are 0x-prefixed storage keys
    entry = bytes.fromhex(hk0) + commit_block.to_bytes(8, "little") + N.enc_compact(0) + (5).to_bytes(8, "little")
    d["kv"][k("TimelockedWeightCommits", [7, 10])] = (N.enc_compact(1) + entry).hex()
    for u, r in enumerate([1, 1, reg_new]):
        d["kv"][k("BlockAtRegistration", [7, u])] = r.to_bytes(8, "little").hex()
    d["kv"][k("LastUpdate", [7])] = (N.enc_compact(3) + b"".join(x.to_bytes(8, "little") for x in [lu_v, 1, 1])).hex()
    d["kv"][k("Weights", [7, 0])] = N.enc_pairs([(1, 30000), (2, 35535)])
    d["kv"][k("SubnetEpochIndex", [7])] = (10).to_bytes(8, "little").hex()
    d["kv"][k("RevealPeriodEpochs", [7])] = (1).to_bytes(8, "little").hex()
    return d


def test_cr_mask_pairs():
    # commit at 500, miner 2 registered at 600, validator's row set at 900 (after registration: not outdated) -> masked
    ps = crmask.masked_pairs(_dump_with(500, 600, 900))
    assert [(p["validator"], p["uid"], p["commit_block"]) for p in ps] == [(0, 2, 500)]
    # commit made after the miner registered -> no mask
    assert crmask.masked_pairs(_dump_with(700, 600, 900)) == []
    # row set before the miner registered -> the outdate mask already drops it, not the column mask
    assert crmask.masked_pairs(_dump_with(500, 600, 550)) == []


def test_cr_mask_verdict_wording():
    view = {"kappa": 0.5, "consensus_uid": 0.0, "uid_registered_at": 600, "src": {"cr_mask": "run_epoch.rs:924"},
            "validators": [{"uid": 0, "hotkey": "5X", "stake_share": 0.9, "permit": True, "active": True, "last_update": 900,
                            "n_weighted": 2, "w_raw_on_uid": 0.54, "w_on_uid": 0.0, "outdated_on_uid": False,
                            "cr_masked_on_uid": True, "clipped_on_uid": 0.0, "pending_commit_block": 500},
                           {"uid": 1, "hotkey": "5Y", "stake_share": 0.1, "permit": True, "active": True, "last_update": 900,
                            "n_weighted": 2, "w_raw_on_uid": 0.0, "w_on_uid": 0.0, "outdated_on_uid": False,
                            "cr_masked_on_uid": False, "clipped_on_uid": 0.0, "pending_commit_block": None}]}
    w = W.Why(7, "2", arch=object())
    cls, txt, facts = w.who_weights(view, 2, 1000)
    assert cls == "commit_reveal_mask"
    assert "pending since block 500" in txt and "(block 600)" in txt and "run_epoch.rs:924" in txt
    assert facts["cr_masked"][0]["uid"] == 0


def test_cr_mask_real_epoch():
    """SN13 epoch 9,697,774 (native dump from finney, replay exact): validators 89, 121 and 227 weight UID 170
    (registered at 9,697,651) but each had a commit pending from before that block, so the column mask drops all three
    and UID 170 is paid 0 (chain Incentive 0)."""
    import gzip, json
    d = json.load(gzip.open(FIX / "crmask" / "dump_13_9697774.json.gz"))
    ps = [p for p in crmask.masked_pairs(d) if p["uid"] == 170]
    assert sorted((p["validator"], p["commit_block"]) for p in ps) == [(89, 9697630), (121, 9697532), (227, 9697531)]
    assert all(p["registered_at"] == 9697651 and p["last_update"] > 9697651 for p in ps)
    pend = crmask.pending_commit_blocks(d)
    assert pend[89] == 9697630 and pend[121] == 9697532 and pend[227] == 9697531
    inc = N.vec(d["chain_at_E"].get(f"Incentive[{(d.get('mech_idx') or [13])[0]}]"), 2)
    assert inc[170] == 0
