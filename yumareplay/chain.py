"""Read one epoch's Yuma inputs from a Bittensor chain via the official SDK (read-only, no wallet)."""
from __future__ import annotations

import time

import bittensor as bt
from bittensor._generated import storage as S

from .yuma import EpochInputs

DEFAULT_NETWORK = "finney"


def _amount(x) -> float:
    """SDK balances are unit-typed (alpha vs TAO); take the raw amount in either unit."""
    for attr in ("alpha", "tao"):
        try:
            return float(getattr(x, attr))
        except Exception:
            continue
    return float(x or 0)


def _vec(v) -> list[int]:
    out = []
    for x in v or []:
        x = getattr(x, "value", x)
        if isinstance(x, dict):
            x = next(iter(x.values()))
        out.append(int(x))
    return out


MECH_STRIDE = 4096   # storage index of mechanism m of a subnet: m * 4096 + netuid


def _plain(v):
    v = getattr(v, "value", v)
    if isinstance(v, dict) and len(v) == 1:
        k, val = next(iter(v.items()))
        return k if val in (None, ()) else _plain(val)
    if isinstance(v, (list, tuple)):
        return [_plain(a) for a in v]
    return v


def _bonds(view, index: int) -> dict:
    out = {}
    for uid, row in view.query_map(S.SubtensorModule.Bonds, [index]):
        r = {int(j): int(_plain(w)) for j, w in (row or [])}
        if r:
            out[int(uid)] = r
    return out


def fetch_bond_inputs(st, netuid: int, E: int) -> dict:
    """What the bonds and dividends step of epoch E needs, plus what the chain stored at E (see yumareplay.bonds)."""
    vb, ve = st.at(E - 1), st.at(E)
    M = S.SubtensorModule
    q = lambda view, item, key=netuid: view.query(item, [key])  # noqa: E731
    count = int(_plain(q(vb, M.MechanismCountCurrent)) or 1)
    mechs = []
    for m in range(count):
        idx = m * MECH_STRIDE + netuid
        mech = {
            "mechid": m,
            "bonds_u16": _bonds(vb, idx),
            "prev_consensus_u16": _vec(q(vb, M.ConsensusByMechanism, idx)),
            "chain_consensus_u16": _vec(q(ve, M.ConsensusByMechanism, idx)),
            "chain_incentive_u16": _vec(q(ve, M.Incentive, idx)),
        }
        if m:   # mechanism 0's weights and last updates are in data/epochs already
            mech["last_update"] = [int(_plain(a)) for a in (q(vb, M.LastUpdate, idx) or [])]
            w = ve.weights.weights(netuid=netuid, mechid=m)
            mech["weights"] = {int(v): {int(u): float(a) for u, a in row.items()} for v, row in w.items()}
        mechs.append(mech)
    split = _plain(q(vb, M.MechanismEmissionSplit))
    av = _plain(q(vb, M.AlphaValues))
    return {
        "netuid": netuid,
        "block": E,
        "prev_block": int(_plain(q(vb, M.LastMechansimStepBlock)) or 0),
        "bonds_penalty": int(_plain(q(vb, M.BondsPenalty)) or 0),
        "bonds_moving_avg": int(_plain(q(vb, M.BondsMovingAverage)) or 0),
        "immunity_period": int(_plain(q(vb, M.ImmunityPeriod)) or 0),
        "tempo": int(_plain(q(vb, M.Tempo)) or 0),
        "liquid_alpha": bool(_plain(q(vb, M.LiquidAlphaOn))),
        "yuma3": bool(_plain(q(vb, M.Yuma3On))),
        "alpha_values": [int(a) for a in av] if av else None,
        "alpha_sigmoid_steepness": int(_plain(q(vb, M.AlphaSigmoidSteepness)) or 0),
        "liquid_alpha_consensus_mode": str(_plain(q(vb, M.LiquidAlphaConsensusMode))),
        "mechanism_split": [int(s) for s in split] if split else None,
        "mechanisms": mechs,
        "chain_dividends_u16": _vec(q(ve, M.Dividends)),
        "chain_consensus_u16": _vec(q(ve, M.Consensus)),
        "chain_emission_rao": _vec(q(ve, M.Emission)),
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }



def fetch_bonds(st, netuid: int, E: int):
    from .bonds import BondInputs
    return BondInputs.from_dict(fetch_bond_inputs(st, netuid, E))


def connect(network: str | None = None):
    """`network` is a name ("finney", "test", "local") or a ws(s):// endpoint; env YR_NETWORK overrides the default."""
    import os
    return bt.Subtensor(network or os.environ.get("YR_NETWORK") or DEFAULT_NETWORK)


def activity_cutoff(hp: dict) -> int:
    factor = hp.get("activity_cutoff_factor")
    tempo = hp.get("tempo") or 360
    if factor:
        return int(factor * tempo / 1000)
    return int(hp.get("activity_cutoff") or 5000)


def fetch_epoch_inputs(st, netuid: int, weights_at: str = "epoch", before_block: int | None = None) -> EpochInputs | None:
    """Inputs for the most recent epoch of `netuid` (or the last epoch at or before `before_block`).

    Stake and registrations are read one block before the epoch. Weights are read at the epoch
    block itself because commit-reveal subnets reveal rows in that block before the epoch runs
    (`weights_at="before"` reads them one block earlier instead).
    """
    view = st.at(before_block) if before_block else st
    now = view.subnets.metagraph(netuid=netuid)
    if now is None or not now.neurons:
        return None
    E = int(now.last_step)
    before = st.at(E - 1)
    hp = (before if before_block else st).subnets.subnet_hyperparameters(netuid=netuid) or {}
    m0 = before.subnets.metagraph(netuid=netuid)
    at_e = st.at(E)
    wview = at_e if weights_at == "epoch" else before
    weights = wview.weights.weights(netuid=netuid)
    # incentive as stored by epoch E itself: a UID re-registered after E has its incentive reset,
    # so the current metagraph can disagree with what the epoch actually paid
    m_e = at_e.subnets.metagraph(netuid=netuid)
    n = len(m0.neurons)
    owner_hk = str(getattr(now, "owner_hotkey", "") or "")
    owner_uid = next((int(x.uid) for x in m0.neurons if str(x.hotkey) == owner_hk), -1)
    kappa = hp.get("kappa", 32767)
    kappa = kappa / 65535 if kappa > 1 else float(kappa)
    return EpochInputs(
        netuid=netuid,
        block=E,
        n=n,
        kappa=kappa,
        activity_cutoff=activity_cutoff(hp),
        stake=[_amount(x.total_stake) for x in m0.neurons],
        validator_permit=[bool(x.validator_permit) for x in m0.neurons],
        last_update=[int(x.last_update) for x in m0.neurons],
        block_at_registration=[int(x.block_at_registration) for x in m0.neurons],
        weights={int(v): {int(u): float(w) for u, w in row.items()} for v, row in weights.items()},
        chain_incentive=[float(x.incentive) for x in m_e.neurons][:n],
        owner_uid=owner_uid,
        meta={
            "name": str(now.name or ""),
            "tempo": int(now.tempo or hp.get("tempo") or 0),
            "yuma_version": hp.get("yuma_version"),
            "epoch_consensus": hp.get("epoch_consensus"),
            "commit_reveal": bool(hp.get("commit_reveal_weights_enabled")),
            "hotkeys": [str(x.hotkey) for x in m0.neurons],
            "network": getattr(st, "network", DEFAULT_NETWORK),
            "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        },
    )
