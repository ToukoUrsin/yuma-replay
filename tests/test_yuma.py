import json
from pathlib import Path

import numpy as np
import pytest

from yumareplay import explain, yuma

FIX = Path(__file__).parent / "fixtures"


def mk(weights, stake, n=None, kappa=0.5, owner=-1, lu=None, reg=None, block=1000):
    n = n or len(stake)
    return yuma.EpochInputs(netuid=1, block=block, n=n, kappa=kappa, activity_cutoff=5000, stake=stake,
                            validator_permit=[s > 0 for s in stake], last_update=lu or [block - 1] * n,
                            block_at_registration=reg or [0] * n, weights=weights, owner_uid=owner)


def test_consensus_clips_minority_weight():
    # validators 0 (60%) and 1 (40%); miners 2 and 3
    x = mk({0: {2: 1.0}, 1: {3: 1.0}}, [60, 40, 0, 0])
    r = yuma.run_epoch(x)
    # miner 3 is backed by only 40% < kappa: consensus 0, clipped to nothing
    assert r.consensus[3] == 0
    assert r.incentive[3] == 0
    assert r.incentive[2] == pytest.approx(1.0)


def test_naive_baseline_differs_from_yuma():
    x = mk({0: {2: 1.0}, 1: {3: 1.0}}, [60, 40, 0, 0])
    assert yuma.naive_incentive(x)[3] == pytest.approx(0.4)


def test_self_weight_masked_except_owner():
    w = {0: {0: 0.5, 2: 0.5}, 1: {0: 0.5, 2: 0.5}}
    no_owner = yuma.run_epoch(mk(w, [70, 30, 0]))
    assert no_owner.incentive[0] == 0          # 0's self weight dropped -> only 30% backs it
    with_owner = yuma.run_epoch(mk(w, [70, 30, 0], owner=0))
    assert with_owner.incentive[0] == pytest.approx(0.5)


def test_outdated_weight_dropped():
    # miner 2 re-registered at block 900, after validator 0 last set weights (800)
    x = mk({0: {2: 1.0}, 1: {2: 1.0}}, [50, 50, 0], lu=[800, 950, 0], reg=[0, 0, 900])
    r = yuma.run_epoch(x)
    assert r.outdated[0, 2] and not r.outdated[1, 2]


def test_inactive_validator_has_no_say():
    x = mk({0: {2: 1.0}, 1: {3: 1.0}}, [60, 40, 0, 0], lu=[1000 - 6000, 999, 0, 0])
    r = yuma.run_epoch(x)
    assert r.incentive[3] == pytest.approx(1.0)


def test_explain_zero_reason_and_whatif():
    x = mk({0: {2: 1.0}, 1: {3: 1.0}}, [60, 40, 0, 0])
    out = explain.explain_uid(x, 3)
    assert out["incentive"] == 0
    assert any("consensus needs" in s for s in out["reasons"])
    wi = explain.what_if(x, 3, validator=0, weight=0.5)
    assert wi["after"] > 0


def test_unknown_uid():
    x = mk({0: {1: 1.0}}, [1, 0])
    assert explain.explain_uid(x, 7)["ok"] is False


@pytest.mark.parametrize("path", sorted(FIX.glob("*.json")), ids=lambda p: p.stem)
def test_recorded_finney_epochs_match_chain(path):
    x = yuma.EpochInputs.from_dict(json.loads(path.read_text()))
    r = yuma.run_epoch(x)
    assert yuma.l1(r.incentive, x.chain_incentive) <= 0.01
