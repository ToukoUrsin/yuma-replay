"""The bonds and dividends half of Yuma: what validators earn. Pure math, no network access.

Follows subtensor's epoch after incentive: bonds penalty interpolates weights toward the clipped
weights, bonds are an exponential moving average of those weights (original Yuma: stake-weighted
and column-normalised; Yuma3: per validator, optionally with liquid alpha), dividends are the
incentive each validator's bonds point at. Subnets with several mechanisms run one epoch per
mechanism and the chain folds dividends and consensus by each mechanism's emission share.
"""
from __future__ import annotations

import gzip
import json
from dataclasses import dataclass, field, replace

import numpy as np

from .yuma import U16, EpochInputs, EpochResult, run_epoch


@dataclass
class Mechanism:
    mechid: int
    bonds_u16: dict[int, dict[int, int]]          # bonds as stored one block before the epoch
    prev_consensus_u16: list[int] = field(default_factory=list)
    chain_consensus_u16: list[int] = field(default_factory=list)
    chain_incentive_u16: list[int] = field(default_factory=list)
    weights: dict[int, dict[int, float]] | None = None   # mechanisms other than 0 carry their own weights
    last_update: list[int] | None = None                  # ... and their own last-update blocks


@dataclass
class BondInputs:
    netuid: int
    block: int
    prev_block: int
    bonds_penalty: int
    bonds_moving_avg: int
    liquid_alpha: bool
    yuma3: bool
    mechanisms: list[Mechanism]
    immunity_period: int = 0
    tempo: int = 0
    alpha_values: list[int] | None = None
    alpha_sigmoid_steepness: int = 0
    liquid_alpha_consensus_mode: str = "Auto"
    mechanism_split: list[int] | None = None
    chain_dividends_u16: list[int] = field(default_factory=list)
    chain_consensus_u16: list[int] = field(default_factory=list)
    chain_emission_rao: list[int] = field(default_factory=list)
    recorded_at: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "BondInputs":
        d = dict(d)
        mechs = []
        for m in d.pop("mechanisms"):
            m = dict(m)
            m["bonds_u16"] = {int(i): {int(j): int(w) for j, w in row.items()} for i, row in m["bonds_u16"].items()}
            if m.get("weights") is not None:
                m["weights"] = {int(v): {int(u): float(w) for u, w in row.items()} for v, row in m["weights"].items()}
            mechs.append(Mechanism(**m))
        return cls(mechanisms=mechs, **d)

    @classmethod
    def load(cls, path) -> "BondInputs":
        with gzip.open(path, "rt") as f:
            return cls.from_dict(json.load(f))


def _fx(a):
    """Round down to a multiple of 2^-32, as an I32F32 fixed-point value would hold it."""
    return np.floor(np.asarray(a, dtype=float) * 4294967296.0) / 4294967296.0


def _colnorm(B: np.ndarray) -> np.ndarray:
    s = B.sum(0, keepdims=True)
    return np.divide(B, s, out=np.zeros_like(B), where=s > 0)


def _matrix(rows: dict[int, dict[int, int]], n: int) -> np.ndarray:
    B = np.zeros((n, n))
    for i, row in rows.items():
        if i < n:
            for j, w in row.items():
                if j < n:
                    B[i, j] = w / U16
    return B


def mechanism_epoch(x: EpochInputs, m: Mechanism) -> EpochInputs:
    """The incentive inputs of mechanism m: same stake and registrations, the mechanism's own weights."""
    if not m.mechid:
        return x
    inc = [v / U16 for v in m.chain_incentive_u16[: x.n]]
    lu = list(m.last_update[: x.n]) if m.last_update else list(x.last_update)
    lu += [0] * (x.n - len(lu))
    return replace(x, weights=m.weights or {}, chain_incentive=inc, last_update=lu)


def _liquid_alphas(b: BondInputs, Wb, B, consensus) -> np.ndarray:
    lo, hi = ((b.alpha_values or [45875, 58982])[0] / U16, (b.alpha_values or [45875, 58982])[1] / U16)
    steep = b.alpha_sigmoid_steepness
    c = consensus[None, :]
    buy = np.clip(Wb - c, 0, 1)
    sell = np.clip(B - Wb, 0, 1)
    diff = np.where(Wb >= B, buy, sell)
    sig = 1.0 / (1.0 + np.exp((steep / -100.0) * (diff - 0.5)))
    return np.clip(lo + sig * (hi - lo), lo, hi)


@dataclass
class BondResult:
    ema_bonds: np.ndarray      # bonds after this epoch (unnormalised for Yuma3, column-normalised otherwise)
    dividends: np.ndarray      # normalised, sums to 1 when any validator earns
    alpha: float | None        # the EMA step when it is one number; None with liquid alpha


def run_bonds(x: EpochInputs, r: EpochResult, b: BondInputs, m: Mechanism) -> BondResult:
    n = x.n
    B = _matrix(m.bonds_u16, n)
    reg = np.asarray(x.block_at_registration[:n], dtype=np.int64)
    B[:, reg > b.prev_block] = 0.0            # bonds on UIDs registered since the last epoch are dropped
    bp = b.bonds_penalty / U16
    Wb = r.W + bp * (r.Wc - r.W)               # bonds penalty 1: bonds follow the clipped weights
    alpha = 1.0 - b.bonds_moving_avg / 1e6
    if b.yuma3:
        cons = r.consensus
        la_alphas = None
        if b.liquid_alpha:
            mode = b.liquid_alpha_consensus_mode
            prev = mode == "Previous" or (mode == "Auto" and b.bonds_penalty == U16)
            if prev and m.prev_consensus_u16:
                cons = np.zeros(n)
                pc = np.asarray(m.prev_consensus_u16[:n], float) / U16
                cons[: len(pc)] = pc
            if np.any(cons != 0):
                la_alphas = _liquid_alphas(b, Wb, B, cons)
        if la_alphas is not None:
            # entries survive only where the validator still sets weight (subtensor mat_ema_alpha_sparse)
            ema = np.where(Wb > 0, np.minimum((1 - la_alphas) * B + la_alphas * Wb, 1.0), 0.0)
        else:
            ema = alpha * Wb + (1 - alpha) * B
        d = (_colnorm(ema) @ r.incentive) * r.stake
    else:
        # the chain does this step in 32.32 fixed point; rounding each intermediate down to 2^-32 the same way
        # makes the u16 results land on the chain's (in floating point a few UIDs fall one unit short)
        q = _fx
        S, I, al = q(r.stake), q(r.incentive), q(alpha)
        delta = q(_colnorm(q(q(Wb) * S[:, None])))
        ema = q(_colnorm(q(al * delta + q(1 - al) * q(_colnorm(q(B))))))
        d = q((ema * I[None, :]).sum(1))
    if d.sum() > 0:
        d = d / d.sum()
        if not b.yuma3:
            d = _fx(d)
    return BondResult(ema_bonds=ema, dividends=d, alpha=None if (b.yuma3 and b.liquid_alpha) else alpha)


def mechanism_weights(b: BondInputs) -> list[float]:
    """Each mechanism's share of the epoch's emission, as the chain splits it (remainder to mechanism 0)."""
    k = len(b.mechanisms)
    R = max(1, sum(b.chain_emission_rao))
    split = b.mechanism_split if b.mechanism_split and len(b.mechanism_split) == k else None
    parts = [R * s // U16 for s in split] if split else [R // k] * k
    parts[0] += R - sum(parts)
    return [p / R for p in parts]


@dataclass
class SubnetBonds:
    mechanisms: list[tuple[Mechanism, EpochResult, BondResult]]
    weights: list[float]
    dividends_u16: np.ndarray        # folded across mechanisms the way the chain stores them
    consensus_u16: np.ndarray
    incentive: np.ndarray            # each UID's share of the subnet's miner emission, all mechanisms
    miner_pool_rao: int              # alpha (in rao) the epoch paid to miners, all mechanisms


def replay(x: EpochInputs, b: BondInputs) -> SubnetBonds:
    n = x.n
    w = mechanism_weights(b)
    div = np.zeros(n, dtype=np.int64)
    con = np.zeros(n, dtype=np.int64)
    inc = np.zeros(n)
    out = []
    for m, wm in zip(b.mechanisms, w):
        xm = mechanism_epoch(x, m)
        rm = x_r = run_epoch(xm)
        bm = run_bonds(xm, rm, b, m)
        div = np.floor(div + np.floor(bm.dividends * U16) * wm).astype(np.int64)
        con = np.floor(con + np.floor(x_r.consensus * U16) * wm).astype(np.int64)
        inc += wm * rm.incentive
        out.append((m, rm, bm))
    R = sum(b.chain_emission_rao)
    return SubnetBonds(mechanisms=out, weights=w, dividends_u16=div, consensus_u16=con, incentive=inc,
                       miner_pool_rao=int(R // 2))


def chain_vec(v: list[int], n: int) -> np.ndarray:
    a = np.zeros(n, dtype=np.int64)
    a[: min(n, len(v))] = np.asarray(v[:n], dtype=np.int64)
    return a
