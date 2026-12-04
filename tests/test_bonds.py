"""Dividends and consensus replayed from the bonds the chain held, against what it stored (bundled data)."""
import json
from pathlib import Path

import pytest

from yumareplay import bonds, explain, yuma

ROOT = Path(__file__).resolve().parents[1]


def _load(n):
    x = yuma.EpochInputs.from_dict(json.loads((ROOT / "data" / "epochs" / f"{n}.json").read_text()))
    b = bonds.BondInputs.load(ROOT / "data" / "bonds" / f"{n}.json.gz")
    assert b.block == x.block
    return x, b


@pytest.mark.parametrize("netuid", [18, 64, 2, 44])
def test_dividends_and_consensus_bit_exact(netuid):
    # 18 and 64: original Yuma; 2: Yuma3 with liquid alpha; 44: two mechanisms, all emission on mechanism 1
    x, b = _load(netuid)
    s = bonds.replay(x, b)
    assert (s.dividends_u16 == bonds.chain_vec(b.chain_dividends_u16, x.n)).all()
    assert (s.consensus_u16 == bonds.chain_vec(b.chain_consensus_u16, x.n)).all()
    for m, rm, _ in s.mechanisms:
        assert (rm.incentive_u16 == bonds.chain_vec(m.chain_incentive_u16, x.n)).all()


def test_validator_earnings():
    x, b = _load(18)
    e = explain.earnings(x, b, 84)
    assert e["dividends_exact"] and e["chain_dividends"] > 0.5
    assert e["emission_alpha"] > 0 and e["dividend_sources"][0]["uid"] == 200


def test_mechanisms_fold_to_one():
    x, b = _load(44)
    assert len(b.mechanisms) == 2 and abs(sum(bonds.mechanism_weights(b)) - 1) < 1e-12
