"""Turn a replayed epoch into a plain-language answer for one UID, plus what-if replays."""
from __future__ import annotations

import copy

import numpy as np

from .yuma import EpochInputs, run_epoch

EPS = 1e-9


def _pct(x: float) -> str:
    if x <= 0:
        return "0%"
    if x < 0.001:
        return "<0.1%"
    return f"{x*100:.1f}%" if x < 0.1 else f"{x*100:.0f}%"


def _w(x: float) -> str:
    """A weight as a share of one validator's weight row."""
    if x <= 0:
        return "0%"
    if x < 0.0001:
        return "<0.01%"
    return f"{x*100:.2f}%" if x < 0.01 else f"{x*100:.1f}%"


def is_yuma(x: EpochInputs) -> bool:
    """Subnets on the Null consensus (epoch_consensus == 1) do not run Yuma; we do not model them."""
    return x.meta.get("epoch_consensus") in (None, 0)


def subnet_summary(x: EpochInputs) -> dict:
    r = run_epoch(x)
    I = r.incentive
    earning = int((I > EPS).sum())
    owner = x.owner_uid
    owner_share = float(I[owner]) if 0 <= owner < x.n else 0.0
    order = np.argsort(-I)
    return {
        "netuid": x.netuid, "name": x.meta.get("name", ""), "block": x.block, "n": x.n,
        "validators": int((r.stake > 0).sum()), "earning": earning,
        "owner_uid": owner, "owner_share": owner_share,
        "top": [{"uid": int(u), "incentive": float(I[u]), "hotkey": (x.meta.get("hotkeys") or [""] * x.n)[u]}
                for u in order[:10] if I[u] > EPS],
        "kappa": x.kappa, "commit_reveal": x.meta.get("commit_reveal"), "yuma_version": x.meta.get("yuma_version"),
        "replay_l1": l1_vs_chain(x, I), "recorded_at": x.meta.get("recorded_at"),
    }


def l1_vs_chain(x: EpochInputs, I) -> float | None:
    if not x.chain_incentive or sum(x.chain_incentive) <= 0:
        return None
    c = np.asarray(_norm(x.chain_incentive), float)
    return float(np.abs(np.asarray(I, float) - c).sum())


def explain_uid(x: EpochInputs, uid: int) -> dict:
    if not (0 <= uid < x.n):
        return {"ok": False, "error": f"UID {uid} is not registered on subnet {x.netuid} (it has UIDs 0-{x.n-1})."}
    if not is_yuma(x):
        ci = _norm(x.chain_incentive)[uid] if x.chain_incentive else None
        stored = f" The chain stored {ci*100:.2f}% of miner incentive for UID {uid}." if ci is not None else ""
        return {"ok": False, "unsupported": True,
                "error": f"Subnet {x.netuid} runs the Null consensus, not Yuma, so Yuma Replay cannot explain it.{stored}"}
    r = run_epoch(x)
    I, s, W, Wc, C = r.incentive, r.stake, r.W, r.Wc, r.consensus
    vp = np.asarray(x.validator_permit[: x.n], bool)
    vals = [int(v) for v in np.where(s > 0)[0]]
    rows = []
    for v in sorted(vals, key=lambda v: -s[v]):
        rows.append({
            "uid": v, "stake_share": float(s[v]), "weight": float(W[v, uid]), "clipped": float(Wc[v, uid]),
            "contribution": float(s[v] * Wc[v, uid]),
            "outdated": bool(r.outdated[v, uid]),
            "hotkey": (x.meta.get("hotkeys") or [""] * x.n)[v] if x.meta.get("hotkeys") else "",
        })
    backing = float(sum(s[v] for v in vals if W[v, uid] > EPS))
    raw = float(sum(s[v] * W[v, uid] for v in vals))
    kept = float(sum(s[v] * Wc[v, uid] for v in vals))
    rank_pos = int((I > I[uid] + EPS).sum()) + 1
    earning = int((I > EPS).sum())
    owner = x.owner_uid
    owner_share = float(I[owner]) if 0 <= owner < x.n else 0.0
    hot = (x.meta.get("hotkeys") or [""] * x.n)
    reg = int(x.block_at_registration[uid])

    reasons: list[str] = []
    if uid == owner:
        if backing > EPS:
            reasons.append(f"UID {uid} is the subnet owner's UID. Validators putting weight here route incentive to the owner (often called burning).")
        else:
            reasons.append(f"UID {uid} is the subnet owner's UID; no validator routed weight to it this epoch.")
    if vp[uid] and s[uid] > 0:
        vtrust = float(Wc[uid].sum())
        reasons.append(f"UID {uid} is a validator with {_pct(float(s[uid]))} of active stake. It earns dividends, not incentive. "
                       f"Its validator trust is {vtrust:.3f}: {_pct(max(0.0, 1 - vtrust))} of its own weights were clipped by consensus this epoch.")
    if I[uid] <= EPS:
        n_out = sum(1 for row in rows if row["outdated"])
        if not vals:
            reasons.append("No validator had active stake and a permit at this epoch, so no UID could earn incentive.")
        elif n_out and backing <= EPS:
            reasons.append(f"This UID registered at block {reg}, after {n_out} validator(s) last set weights, so the chain drops their weight to it as outdated. "
                           "It starts earning once validators set weights again.")
        elif backing <= EPS:
            reasons.append(f"None of the {len(vals)} active validators gave this UID any weight.")
        else:
            reasons.append(f"Validators holding {_pct(backing)} of stake gave it weight, but consensus needs {_pct(x.kappa)}: "
                           f"the stake-weighted consensus for this UID is {_w(float(C[uid]))}, so every weight above it was clipped to that and it earned nothing.")
    else:
        clipped_frac = 1 - kept / raw if raw > EPS else 0.0
        reasons.append(f"It earned {float(I[uid])*100:.{2 if I[uid] < 0.01 else 1}f}% of this subnet's miner incentive (rank {rank_pos} of {earning} earning UIDs). "
                       f"Validators holding {_pct(backing)} of stake scored it; {_pct(clipped_frac)} of the weight they gave was clipped at the consensus line ({_w(float(C[uid]))} of a validator's weights).")
    if owner_share > 0.05 and uid != owner:
        reasons.append(f"Context: the owner's UID {owner} took {_pct(owner_share)} of this epoch's incentive, which leaves {_pct(1-owner_share)} for everyone else.")

    # the single biggest lever: weight from the validator who could add most
    lever = None
    best_gain = 0.0
    for row in rows:
        v = row["uid"]
        if v == uid:
            continue
        gain = s[v] * max(0.0, C[uid] - Wc[v, uid]) if C[uid] > EPS else 0.0
        if gain > best_gain:
            best_gain, lever = gain, v
    if lever is None and backing > EPS:
        # zeroed by consensus: the biggest validator that gave nothing is the one that could lift it over kappa
        idle = [row["uid"] for row in rows if row["uid"] != uid and row["weight"] <= EPS]
        if idle:
            lever = max(idle, key=lambda v: s[v])
            if I[uid] <= EPS and backing + s[lever] >= x.kappa:
                reasons.append(f"Validator {lever} holds {_pct(float(s[lever]))} of stake and gave it nothing. "
                               "If it also scored this UID, backing would pass kappa; try it with the slider below.")
    return {
        "ok": True, "netuid": x.netuid, "uid": uid, "hotkey": hot[uid] if uid < len(hot) else "",
        "block": x.block, "incentive": float(I[uid]), "chain_incentive": _norm(x.chain_incentive)[uid] if x.chain_incentive else None,
        "rank": rank_pos, "earning": earning, "consensus": float(C[uid]), "backing_stake": backing,
        "raw_weight": raw, "kept_weight": kept, "registered_at": reg, "is_validator": bool(vp[uid] and s[uid] > 0),
        "owner_uid": owner, "owner_share": owner_share, "kappa": x.kappa,
        "vtrust": float(Wc[uid].sum()) if (vp[uid] and s[uid] > 0) else None,
        "validators": rows, "reasons": reasons, "lever_validator": lever,
    }


def _norm(v):
    a = np.asarray(v, float)
    return (a / a.sum()).tolist() if a.sum() > 0 else a.tolist()


def what_if(x: EpochInputs, uid: int, *, validator: int | None = None, weight: float | None = None,
            kappa: float | None = None, drop_validator: int | None = None) -> dict:
    """Replay the same epoch with one change and return the UID's old and new incentive.

    validator+weight: that validator's weight to `uid` becomes `weight` of its row (the rest is rescaled).
    kappa: change the consensus threshold. drop_validator: remove one validator's stake.
    """
    r0 = run_epoch(x)
    base = r0.incentive
    for v in (validator, drop_validator):
        if v is not None and not (0 <= v < x.n and r0.stake[v] > 0):
            raise ValueError(f"UID {v} is not a validator with active stake on subnet {x.netuid}.")
    if validator is not None and validator == uid:
        raise ValueError("Pick a validator other than the UID itself.")
    y = copy.deepcopy(x)
    if kappa is not None:
        y.kappa = float(min(max(kappa, 0.0), 1.0))
    if validator is not None and weight is not None:
        w = float(min(max(weight, 0.0), 1.0))
        row = dict(y.weights.get(validator, {}))
        rest = {k: v for k, v in row.items() if k != uid}
        tot = sum(rest.values())
        row = {k: (v / tot) * (1 - w) for k, v in rest.items()} if tot > 0 else {}
        if w > 0:
            row[uid] = w
        y.weights[validator] = row
        if y.last_update[validator] < y.block_at_registration[uid]:
            y.last_update[validator] = y.block   # a fresh set_weights call
    if drop_validator is not None and 0 <= drop_validator < y.n:
        y.stake[drop_validator] = 0.0
    new = run_epoch(y).incentive
    return {"uid": uid, "before": float(base[uid]), "after": float(new[uid]),
            "owner_before": float(base[x.owner_uid]) if 0 <= x.owner_uid < x.n else 0.0,
            "owner_after": float(new[x.owner_uid]) if 0 <= x.owner_uid < x.n else 0.0}
