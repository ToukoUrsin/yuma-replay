"""Turn a replayed epoch into a plain-language answer for one UID, plus history and what-if replays."""
from __future__ import annotations

import copy

import numpy as np

from .yuma import U16, EpochInputs, chain_u16, run_epoch, to_u16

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


def _inc(x: float) -> str:
    return f"{x*100:.{2 if x < 0.01 else 1}f}%"


def is_yuma(x: EpochInputs) -> bool:
    """Subnets on the Null consensus (epoch_consensus == 1) do not run Yuma; we do not model them."""
    return x.meta.get("epoch_consensus") in (None, 0)


def _hotkeys(x: EpochInputs) -> list[str]:
    return x.meta.get("hotkeys") or [""] * x.n


def subnet_summary(x: EpochInputs) -> dict:
    r = run_epoch(x)
    q = r.incentive_u16
    owner = x.owner_uid
    order = np.argsort(-q, kind="stable")
    hk = _hotkeys(x)
    c = chain_u16(x) if x.chain_incentive else None
    return {
        "netuid": x.netuid, "name": x.meta.get("name", ""), "block": x.block, "n": x.n,
        "validators": int((r.stake > 0).sum()), "earning": int((q > 0).sum()),
        "owner_uid": owner, "owner_share": float(q[owner] / U16) if 0 <= owner < x.n else 0.0,
        "top": [{"uid": int(u), "incentive": float(q[u] / U16), "hotkey": hk[u]} for u in order[:10] if q[u] > 0],
        "kappa": x.kappa, "commit_reveal": x.meta.get("commit_reveal"), "yuma_version": x.meta.get("yuma_version"),
        "uids_differ": int((q != c).sum()) if c is not None else None,
        "recorded_at": x.meta.get("recorded_at"),
    }


def _cause(x: EpochInputs, r, uid: int) -> dict:
    """Why one UID got what it got in one epoch, as a short code plus the numbers behind it."""
    s, W = r.stake, r.W
    vp = np.asarray(x.validator_permit[: x.n], bool)
    q = int(r.incentive_u16[uid])
    backing = float(s[W[:, uid] > EPS].sum())
    if vp[uid] and s[uid] > 0:
        code = "validator"
    elif q > 0:
        code = "earned"
    elif s.sum() <= 0:
        code = "no_validators"
    elif backing > EPS:
        code = "clipped"
    elif bool(r.outdated[:, uid].any()):
        code = "outdated"
    else:
        code = "no_weight"
    return {"code": code, "u16": q, "backing": backing, "consensus": float(r.consensus[uid])}


def explain_uid(x: EpochInputs, uid: int) -> dict:
    if not (0 <= uid < x.n):
        return {"ok": False, "error": f"UID {uid} is not registered on subnet {x.netuid} (it has UIDs 0-{x.n-1})."}
    if not is_yuma(x):
        ci = float(chain_u16(x)[uid] / U16) if x.chain_incentive else None
        stored = f" The chain stored {ci*100:.2f}% of miner incentive for UID {uid}." if ci is not None else ""
        return {"ok": False, "unsupported": True,
                "error": f"Subnet {x.netuid} runs the Null consensus, not Yuma, so Yuma Replay cannot explain it.{stored}"}
    r = run_epoch(x)
    s, W, Wc, C = r.stake, r.W, r.Wc, r.consensus
    q = r.incentive_u16
    c = chain_u16(x) if x.chain_incentive else None
    vp = np.asarray(x.validator_permit[: x.n], bool)
    vals = [int(v) for v in np.where(s > 0)[0]]
    hot = _hotkeys(x)
    rows = [{
        "uid": v, "stake_share": float(s[v]), "weight": float(W[v, uid]), "clipped": float(Wc[v, uid]),
        "contribution": float(s[v] * Wc[v, uid]), "outdated": bool(r.outdated[v, uid]), "hotkey": hot[v],
    } for v in sorted(vals, key=lambda v: -s[v])]
    backing = float(sum(s[v] for v in vals if W[v, uid] > EPS))
    raw = float(sum(s[v] * W[v, uid] for v in vals))
    kept = float(sum(s[v] * Wc[v, uid] for v in vals))
    inc = float(q[uid] / U16)
    rank_pos = int((q > q[uid]).sum()) + 1
    earning = int((q > 0).sum())
    owner = x.owner_uid
    owner_share = float(q[owner] / U16) if 0 <= owner < x.n else 0.0
    reg = int(x.block_at_registration[uid])
    is_val = bool(vp[uid] and s[uid] > 0)

    reasons: list[str] = []
    own: list[dict] = []
    vtrust = None
    if uid == owner:
        if q[uid] > 0:
            reasons.append(f"UID {uid} is the subnet owner's UID. Validators putting weight here route incentive to the owner (often called burning); "
                           f"this epoch that was {_inc(inc)} of the subnet's miner incentive.")
        elif backing > EPS:
            reasons.append(f"UID {uid} is the subnet owner's UID. Validators holding {_pct(backing)} of stake put weight on it, but less than kappa agreed, so it received no miner incentive this epoch.")
        else:
            reasons.append(f"UID {uid} is the subnet owner's UID; no validator routed weight to it this epoch.")
    if is_val:
        vtrust = float(Wc[uid].sum())
        cut = [(int(u), float(W[uid, u]), float(Wc[uid, u])) for u in np.where(W[uid] > EPS)[0]]
        cut.sort(key=lambda t: -(t[1] - t[2]))
        own = [{"uid": u, "weight": w, "kept": k, "consensus": float(C[u]), "incentive": float(q[u] / U16)}
               for u, w, k in sorted(cut, key=lambda t: -t[1])[:15]]
        reasons.append(f"UID {uid} is a validator with {_pct(float(s[uid]))} of active stake. It earns dividends, not miner incentive.")
        worst = [t for t in cut if t[1] - t[2] > EPS][:3]
        if not cut:
            msg = "It set no weights that count this epoch. "
        elif vtrust >= 0.9995:
            msg = f"Its validator trust is {vtrust:.3f}: consensus kept all the weight it set. "
        else:
            msg = f"Its validator trust is {vtrust:.3f}: consensus kept {_pct(vtrust)} of the weight it set and clipped the rest. "
        if worst:
            msg += "Most clipped: " + "; ".join(f"UID {u} (gave {_w(w)}, consensus {_w(k)})" for u, w, k in worst) + "."
        reasons.append(msg.strip())
    elif q[uid] == 0:
        n_out = sum(1 for row in rows if row["outdated"])
        if not vals:
            reasons.append("No validator had active stake and a permit at this epoch, so no UID could earn incentive.")
        elif n_out and backing <= EPS:
            reasons.append(f"This UID registered at block {reg}, after {n_out} validator(s) last set weights, so the chain drops their weight to it as outdated. "
                           "It starts earning once validators set weights again.")
        elif backing <= EPS:
            reasons.append(f"None of the {len(vals)} active validators gave this UID any weight this epoch.")
        else:
            reasons.append(f"Validators holding {_pct(backing)} of stake gave it weight, but consensus needs {_pct(x.kappa)}: "
                           f"the stake-weighted consensus for this UID is {_w(float(C[uid]))}, so every weight above it was clipped to that and it earned nothing.")
    else:
        clipped_frac = 1 - kept / raw if raw > EPS else 0.0
        reasons.append(f"It earned {_inc(inc)} of this subnet's miner incentive (rank {rank_pos} of {earning} earning UIDs). "
                       f"Validators holding {_pct(backing)} of stake scored it; {_pct(clipped_frac)} of the weight they gave was clipped at the consensus line ({_w(float(C[uid]))} of a validator's weights).")
    if owner_share > 0.05 and uid != owner and not is_val:
        reasons.append(f"Context: the owner's UID {owner} took {_pct(owner_share)} of this epoch's incentive, which leaves {_pct(1-owner_share)} for everyone else.")

    # the single biggest lever: weight from the validator who could add most
    lever, best_gain = None, 0.0
    for row in rows:
        v = row["uid"]
        if v == uid:
            continue
        gain = s[v] * max(0.0, C[uid] - Wc[v, uid]) if C[uid] > EPS else 0.0
        if gain > best_gain:
            best_gain, lever = gain, v
    if lever is None and backing > EPS:
        idle = [row["uid"] for row in rows if row["uid"] != uid and row["weight"] <= EPS]
        if idle:
            lever = max(idle, key=lambda v: s[v])
            if q[uid] == 0 and backing + s[lever] >= x.kappa:
                reasons.append(f"Validator {lever} holds {_pct(float(s[lever]))} of stake and gave it nothing. "
                               "If it also scored this UID, backing would pass kappa; a what-if replay shows by how much.")
    return {
        "ok": True, "netuid": x.netuid, "uid": uid, "hotkey": hot[uid] if uid < len(hot) else "",
        "block": x.block, "incentive": inc, "incentive_u16": int(q[uid]),
        "chain_incentive": float(c[uid] / U16) if c is not None else None,
        "chain_u16": int(c[uid]) if c is not None else None,
        "rank": rank_pos, "earning": earning, "consensus": float(C[uid]), "backing_stake": backing,
        "raw_weight": raw, "kept_weight": kept, "registered_at": reg, "is_validator": is_val,
        "owner_uid": owner, "owner_share": owner_share, "kappa": x.kappa, "vtrust": vtrust, "own_weights": own,
        "validators": rows, "reasons": reasons, "lever_validator": lever,
    }


def history(epochs: list[EpochInputs], uid: int) -> dict:
    """One UID across recorded epochs (oldest first; the last one is the current epoch).

    Stops at an epoch where a different hotkey held the UID. `change` names the validator whose
    stake-weighted weight to the UID moved most between the latest epoch and the last one that paid differently.
    """
    if not epochs:
        return {"epochs": [], "change": None}
    hk_now = _hotkeys(epochs[-1])[uid] if uid < epochs[-1].n else ""
    out, runs = [], []
    for x in reversed(epochs):
        if uid >= x.n or _hotkeys(x)[uid] != hk_now:
            out.append({"block": x.block, "code": "other_hotkey"})
            break
        r = run_epoch(x)
        cz = _cause(x, r, uid)
        c = chain_u16(x) if x.chain_incentive else None
        out.append({"block": x.block, "code": cz["code"], "incentive": cz["u16"] / U16,
                    "chain": float(c[uid] / U16) if c is not None else None,
                    "exact": bool(c is not None and c[uid] == cz["u16"]),
                    "backing": cz["backing"], "consensus": cz["consensus"]})
        runs.append((x, r))
    out.reverse()
    change = None
    if len(runs) >= 2:
        (x1, r1) = runs[0]
        for (x0, r0) in runs[1:]:
            q0, q1 = int(r0.incentive_u16[uid]), int(r1.incentive_u16[uid])
            if abs(q1 - q0) <= max(1, 0.05 * max(q0, q1)):
                continue
            n = min(x0.n, x1.n)
            d = r1.stake[:n] * r1.W[:n, uid] - r0.stake[:n] * r0.W[:n, uid]
            v = int(np.argmax(np.abs(d)))
            if abs(d[v]) > EPS:
                change = {"from_block": x0.block, "to_block": x1.block, "from": q0 / U16, "to": q1 / U16, "validator": v,
                          "stake_from": float(r0.stake[v]), "stake_to": float(r1.stake[v]),
                          "weight_from": float(r0.W[v, uid]), "weight_to": float(r1.W[v, uid])}
            break
    return {"epochs": out, "change": change}


def what_if(x: EpochInputs, uid: int, *, validator: int | None = None, weight: float | None = None,
            kappa: float | None = None, drop_validator: int | None = None) -> dict:
    """Replay the same epoch with one change and return the UID's old and new incentive (as the chain would store it).

    validator+weight: that validator's weight to `uid` becomes `weight` of its row (the rest is rescaled).
    kappa: change the consensus threshold. drop_validator: remove one validator's stake.
    """
    if weight is not None and not 0 <= weight <= 1:
        raise ValueError("weight must be between 0 and 1.")
    if kappa is not None and not 0 <= kappa <= 1:
        raise ValueError("kappa must be between 0 and 1.")
    r0 = run_epoch(x)
    base = r0.incentive_u16
    for v in (validator, drop_validator):
        if v is not None and not (0 <= v < x.n and r0.stake[v] > 0):
            raise ValueError(f"UID {v} is not a validator with active stake on subnet {x.netuid}.")
    if validator is not None and validator == uid:
        raise ValueError("Pick a validator other than the UID itself.")
    y = copy.deepcopy(x)
    if kappa is not None:
        y.kappa = float(kappa)
    if validator is not None and weight is not None:
        w = float(weight)
        row = dict(y.weights.get(validator, {}))
        rest = {k: v for k, v in row.items() if k != uid}
        tot = sum(rest.values())
        row = {k: (v / tot) * (1 - w) for k, v in rest.items()} if tot > 0 else {}
        if w > 0:
            row[uid] = w
        y.weights[validator] = row
        if y.last_update[validator] < y.block_at_registration[uid]:
            y.last_update[validator] = y.block   # a fresh set_weights call
    if drop_validator is not None:
        y.stake[drop_validator] = 0.0
    new = to_u16(run_epoch(y).incentive)
    o = x.owner_uid
    return {"uid": uid, "before": float(base[uid] / U16), "after": float(new[uid] / U16),
            "owner_before": float(base[o] / U16) if 0 <= o < x.n else 0.0,
            "owner_after": float(new[o] / U16) if 0 <= o < x.n else 0.0,
            "earning_before": int((base > 0).sum()), "earning_after": int((new > 0).sum())}
