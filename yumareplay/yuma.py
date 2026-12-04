"""Pure Yuma consensus math (incentive side). No network access.

Inputs are plain lists so a replay can be saved to JSON and re-run offline.
Follows subtensor's epoch: active stake of permitted validators, outdated-weight
mask, row-normalised weights, stake-weighted kappa-quantile consensus per miner,
weights clipped at consensus, rank = stake @ clipped weights, incentive = rank / sum.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


@dataclass
class EpochInputs:
    netuid: int
    block: int                      # epoch block whose incentive we reproduce
    n: int
    kappa: float                    # 0..1
    activity_cutoff: int
    stake: list[float]              # stake weight per uid (alpha units)
    validator_permit: list[bool]
    last_update: list[int]
    block_at_registration: list[int]
    weights: dict[int, dict[int, float]]   # validator uid -> {miner uid: weight}
    chain_incentive: list[float] = field(default_factory=list)   # what the chain stored at `block`
    owner_uid: int = -1             # subnet owner's uid: the chain lets it keep weight on itself (the "burn" uid)
    meta: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict) -> "EpochInputs":
        d = dict(d)
        d["weights"] = {int(v): {int(u): float(w) for u, w in row.items()} for v, row in d["weights"].items()}
        return cls(**d)


U16 = 65535   # the chain stores incentive as a u16 share of u16::MAX


def to_u16(v) -> np.ndarray:
    """What the chain stores: floor(normalised value * 65535)."""
    return np.floor(np.asarray(v, float) * U16).astype(np.int64)


def chain_u16(x: "EpochInputs") -> np.ndarray:
    """The chain's stored incentive as integers (the SDK hands them over as u16 / 65535)."""
    return np.rint(np.asarray(x.chain_incentive[: x.n], float) * U16).astype(np.int64)


@dataclass
class EpochResult:
    stake: np.ndarray        # normalised active validator stake
    W: np.ndarray            # masked, row-normalised weights
    consensus: np.ndarray    # per-miner consensus weight
    Wc: np.ndarray           # clipped weights
    rank: np.ndarray
    incentive: np.ndarray
    active: np.ndarray
    outdated: np.ndarray     # bool matrix: weight dropped because miner re-registered after the validator's last update

    @property
    def incentive_u16(self) -> np.ndarray:
        return to_u16(self.incentive)


def weighted_quantile_consensus(stake: np.ndarray, W: np.ndarray, kappa: float) -> np.ndarray:
    """For each miner column, the largest weight that validators holding >= kappa of stake gave at least.

    Matches subtensor's weighted_median_col: the consensus weight c_j is the highest w such that
    the stake of validators with W[i, j] >= w is at least kappa of the total.
    """
    n = W.shape[1]
    total = stake.sum()
    C = np.zeros(n)
    if total <= 0:
        return C
    for j in range(n):
        col = W[:, j]
        order = np.argsort(-col)            # high weights first
        cum = np.cumsum(stake[order])
        k = int(np.searchsorted(cum, kappa * total - 1e-12))
        if k >= len(order):
            k = len(order) - 1
        C[j] = col[order[k]]
    return C


def run_epoch(x: EpochInputs) -> EpochResult:
    n = x.n
    stake = np.asarray(x.stake[:n], dtype=float)
    vp = np.asarray(x.validator_permit[:n], dtype=bool)
    lu = np.asarray(x.last_update[:n], dtype=np.int64)
    reg = np.asarray(x.block_at_registration[:n], dtype=np.int64)
    active = (x.block - lu) <= x.activity_cutoff

    W = np.zeros((n, n))
    for v, row in x.weights.items():
        if v >= n:
            continue
        for u, w in row.items():
            if u < n:
                W[v, u] = w
    W[~vp, :] = 0.0
    keep = W[x.owner_uid, x.owner_uid] if 0 <= x.owner_uid < n else 0.0
    np.fill_diagonal(W, 0.0)             # validators cannot score themselves ...
    if 0 <= x.owner_uid < n:
        W[x.owner_uid, x.owner_uid] = keep   # ... except the subnet owner's uid (subtensor mask_diag_except_index)
    outdated = (reg[None, :] > lu[:, None]) & (W > 0)
    W[outdated] = 0.0
    rs = W.sum(1, keepdims=True)
    W = np.divide(W, rs, out=np.zeros_like(W), where=rs > 0)

    s = np.where(vp & active, stake, 0.0)
    s = s / s.sum() if s.sum() > 0 else s
    C = weighted_quantile_consensus(s, W, x.kappa)
    Wc = np.minimum(W, C[None, :])
    R = s @ Wc
    I = R / R.sum() if R.sum() > 0 else R
    return EpochResult(stake=s, W=W, consensus=C, Wc=Wc, rank=R, incentive=I, active=active, outdated=outdated)


def naive_incentive(x: EpochInputs) -> np.ndarray:
    """Baseline most explainers use: stake-weighted average of raw weights, no consensus clipping."""
    r = run_epoch(x)
    R = r.stake @ r.W
    return R / R.sum() if R.sum() > 0 else R


def l1(a, b) -> float:
    a = np.asarray(a, float); b = np.asarray(b, float)
    a = a / a.sum() if a.sum() > 0 else a
    b = b / b.sum() if b.sum() > 0 else b
    return float(np.abs(a - b).sum())
