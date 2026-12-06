"""Turn a replayed epoch into a plain-language answer for one UID, plus history and what-if replays."""
from __future__ import annotations

import copy

import numpy as np

from . import bonds as bondmath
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
        "validators_top": [{"uid": int(v), "stake": float(r.stake[v] / r.stake.sum())} for v in np.argsort(-r.stake, kind="stable")[:8] if r.stake[v] > 0],
        "zero_sample": [int(u) for u in range(x.n) if q[u] == 0 and r.stake[u] <= 0 and u != owner][:12],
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


def main_epoch(x: EpochInputs, b: "bondmath.BondInputs | None") -> tuple[EpochInputs, int]:
    """The epoch inputs of the mechanism that gets most of the subnet's emission (mechanism 0 on single-mechanism subnets)."""
    if b is None or b.block != x.block or len(b.mechanisms) < 2:
        return x, 0
    w = bondmath.mechanism_weights(b)
    m = b.mechanisms[max(range(len(w)), key=w.__getitem__)]
    return bondmath.mechanism_epoch(x, m), m.mechid


def explain_uid(x: EpochInputs, uid: int, b: "bondmath.BondInputs | None" = None) -> dict:
    if not (0 <= uid < x.n):
        return {"ok": False, "error": f"UID {uid} is not registered on subnet {x.netuid} (it has UIDs 0-{x.n-1})."}
    if not is_yuma(x):
        ci = float(chain_u16(x)[uid] / U16) if x.chain_incentive else None
        stored = f" The chain stored {ci*100:.2f}% of miner incentive for UID {uid}." if ci is not None else ""
        return {"ok": False, "unsupported": True,
                "error": f"Subnet {x.netuid} runs the Null consensus, not Yuma, so Yuma Replay cannot explain it.{stored}"}
    x0, (x, mech) = x, main_epoch(x, b)     # explain the mechanism that carries the emission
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
        worst = [t for t in cut if t[1] - t[2] >= 5e-4][:3]   # a clip below display precision would read as "gave 70.0%, consensus 70.0%"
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
            lu = [int(x.last_update[v]) for v in vals]
            per = sorted(int((W[v] > EPS).sum()) for v in vals)
            med = per[len(per) // 2]
            reasons.append(f"All of them set weights after it registered (block {reg:,}), the latest {x.block - max(lu):,} blocks before this epoch, "
                           f"so they had it in view and scored it zero. They put weight on {med} UID{'s' if med != 1 else ''} each (median) of {x.n}; "
                           "what decides that set is the subnet's own validator code, which Yuma does not see.")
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
    e = None
    if b is not None and b.block == x.block:
        e = earnings(x0, b, uid)
        reasons.extend(earnings_text(x, e, uid, is_val, int(q[uid]), mech))
    return {
        "ok": True, "mechanism": mech, "netuid": x.netuid, "uid": uid, "hotkey": hot[uid] if uid < len(hot) else "", "earnings": e,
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
    top = epochs[-1].block
    tempo = int(epochs[-1].meta.get("tempo") or 0) or 360
    back = lambda blk: int(round((top - blk) / tempo))  # noqa: E731
    out, runs = [], []
    for x in reversed(epochs):
        if uid >= x.n or _hotkeys(x)[uid] != hk_now:
            out.append({"block": x.block, "epochs_back": back(x.block), "code": "other_hotkey"})
            break
        r = run_epoch(x)
        cz = _cause(x, r, uid)
        c = chain_u16(x) if x.chain_incentive else None
        out.append({"block": x.block, "epochs_back": back(x.block), "code": cz["code"], "incentive": cz["u16"] / U16,
                    "chain": float(c[uid] / U16) if c is not None else None,
                    "exact": bool(c is not None and c[uid] == cz["u16"]),
                    "backing": cz["backing"], "consensus": cz["consensus"]})
        runs.append((x, r))
    out.reverse()
    change = None
    if len(runs) >= 2:
        (x1, r1) = runs[0]
        for i, (x0, r0) in enumerate(runs[1:], 1):
            q0, q1 = int(r0.incentive_u16[uid]), int(r1.incentive_u16[uid])
            if abs(q1 - q0) <= max(1, 0.05 * max(q0, q1)):
                continue
            n = min(x0.n, x1.n)
            d = r1.stake[:n] * r1.W[:n, uid] - r0.stake[:n] * r0.W[:n, uid]
            v = int(np.argmax(np.abs(d)))
            if abs(d[v]) > EPS:
                change = {"from_block": x0.block, "to_block": x1.block, "epochs_apart": back(x0.block) - back(x1.block),
                          "from": q0 / U16, "to": q1 / U16, "validator": v,
                          "stake_from": float(r0.stake[v]), "stake_to": float(r1.stake[v]),
                          "weight_from": float(r0.W[v, uid]), "weight_to": float(r1.W[v, uid]),
                          # epochs between the two that were not recorded: the move happened in one of them, which one is unknown
                          "unrecorded": max(0, back(x0.block) - back(x1.block) - i)}
            break
    return {"epochs": out, "change": change, "tempo": tempo}


def what_if(x: EpochInputs, uid: int, *, validator: int | None = None, weight: float | None = None,
            kappa: float | None = None, drop_validator: int | None = None, b: "bondmath.BondInputs | None" = None,
            dividends_of: int | None = None) -> dict:
    """Replay the same epoch with one change and return the UID's old and new incentive (as the chain would store it).

    validator+weight: that validator's weight to `uid` becomes `weight` of its row (the rest is rescaled).
    kappa: change the consensus threshold. drop_validator: remove one validator's stake.
    """
    if weight is not None and not 0 <= weight <= 1:
        raise ValueError("weight must be between 0 and 1.")
    if kappa is not None and not 0 <= kappa <= 1:
        raise ValueError("kappa must be between 0 and 1.")
    x0, (x, mech) = x, main_epoch(x, b)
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
    e = earnings(x0, b, uid) if b is not None and b.block == x0.block else None
    div = None
    if e is not None and dividends_of is not None and len(b.mechanisms) == 1 and 0 <= dividends_of < x.n:
        # the same change run through the bonds step: that validator's dividends this epoch (bonds carry it into later epochs)
        d0 = bondmath.replay(x0, b).dividends_u16[dividends_of] / U16
        d1 = bondmath.replay(y, b).dividends_u16[dividends_of] / U16
        vpool = sum(b.chain_emission_rao) / RAO - e["miner_pool_alpha"]
        div = {"uid": int(dividends_of), "before": float(d0), "after": float(d1),
               "alpha_before": float(d0 * vpool), "alpha_after": float(d1 * vpool)}
    return {**what_if_alpha(e, float(base[uid] / U16), float(new[uid] / U16), mech), "mechanism": mech, "dividends": div,
            "uid": uid, "before": float(base[uid] / U16), "after": float(new[uid] / U16),
            "changes": {k: v for k, v in (("validator", validator), ("weight", weight), ("kappa", kappa), ("drop", drop_validator)) if v is not None},
            "owner_before": float(base[o] / U16) if 0 <= o < x.n else 0.0,
            "owner_after": float(new[o] / U16) if 0 <= o < x.n else 0.0,
            "earning_before": int((base > 0).sum()), "earning_after": int((new > 0).sum())}


RAO = 1e9


def _alpha(rao: float) -> str:
    a = rao / RAO
    return f"{a:,.0f}" if a >= 100 else (f"{a:,.2f}" if a >= 1 else f"{a:.4f}")


def prune_order(x: EpochInputs, b: "bondmath.BondInputs") -> list[int]:
    """UIDs in the order the chain would replace them when a new key registers (subtensor get_neuron_to_prune):
    lowest emission first among UIDs out of immunity, ties to the earlier registration, then the lower UID.
    The owner's UID is exempt; other owner UIDs the chain keeps immune are not known here."""
    n = x.n
    em = bondmath.chain_vec(b.chain_emission_rao, n)
    reg = np.asarray(x.block_at_registration[:n], dtype=np.int64)
    free = [u for u in range(n) if u != x.owner_uid and x.block - reg[u] >= b.immunity_period]
    return sorted(free, key=lambda u: (int(em[u]), int(reg[u]), u))


def earnings(x: EpochInputs, b: "bondmath.BondInputs", uid: int) -> dict:
    """The money side of one UID at this epoch: dividends replayed from bonds, alpha the chain paid,
    mechanisms, immunity and place in the deregistration line."""
    n = x.n
    s = bondmath.replay(x, b)
    cd = bondmath.chain_vec(b.chain_dividends_u16, n)
    cc = bondmath.chain_vec(b.chain_consensus_u16, n)
    em = bondmath.chain_vec(b.chain_emission_rao, n)
    R = int(em.sum())
    blocks = max(1, b.block - b.prev_block) if b.prev_block else max(1, b.tempo or 360)
    per_day = 7200 / blocks
    reg = int(x.block_at_registration[uid])
    imm_end = reg + b.immunity_period
    order = prune_order(x, b)
    mechs = []
    for (m, rm, bm), w in zip(s.mechanisms, s.weights):
        ci = bondmath.chain_vec(m.chain_incentive_u16, n)
        mechs.append({"mechid": m.mechid, "share": w, "incentive": float(rm.incentive_u16[uid] / U16),
                      "chain_incentive": float(ci[uid] / U16), "incentive_exact": bool(int(rm.incentive_u16[uid]) == int(ci[uid])),
                      "uids_differ": int((rm.incentive_u16 != ci).sum())})
    # where a validator's dividends come from: its normalised bonds times what each miner earned (main mechanism)
    main = max(range(len(s.mechanisms)), key=lambda i: s.weights[i])
    m, rm, bm = s.mechanisms[main]
    Bn = bondmath._colnorm(bm.ema_bonds)
    contrib = Bn[uid] * rm.incentive
    tot = float(contrib.sum())
    sources = [{"uid": int(j), "bond_share": float(Bn[uid, j]), "incentive": float(rm.incentive_u16[j] / U16),
                "part": float(contrib[j] / tot) if tot > 0 else 0.0}
               for j in np.argsort(-contrib)[:8] if contrib[j] > 0]
    return {
        "block": b.block, "blocks_per_epoch": blocks, "epochs_per_day": per_day,
        "dividends": float(s.dividends_u16[uid] / U16), "chain_dividends": float(cd[uid] / U16),
        "dividends_exact": bool(s.dividends_u16[uid] == cd[uid]),
        "subnet_dividends_differ": int((s.dividends_u16 != cd).sum()),
        "consensus_exact": bool(s.consensus_u16[uid] == cc[uid]),
        "subnet_consensus_differ": int((s.consensus_u16 != cc).sum()),
        "emission_alpha": float(em[uid] / RAO), "epoch_alpha": float(R / RAO),
        "miner_pool_alpha": float(R / RAO * (0.5 if s.dividends_u16.sum() > 0 else 1.0)),
        "mechanisms": mechs, "main_mechanism": s.mechanisms[main][0].mechid,
        "yuma3": b.yuma3, "liquid_alpha": b.liquid_alpha, "bonds_penalty": b.bonds_penalty / U16,
        "bonds_moving_avg": b.bonds_moving_avg / 1e6,
        "dividend_sources": sources,
        "registered_at": reg, "immunity_period": b.immunity_period, "immune": bool(x.block < imm_end),
        "immunity_ends": imm_end, "prune_position": (order.index(uid) + 1) if uid in order else None,
        "prune_pool": len(order),
    }


def earnings_text(x: EpochInputs, e: dict, uid: int, is_val: bool, q_uid: int, mech: int = 0) -> list[str]:
    out = []
    per_day = e["epochs_per_day"]
    a = e["emission_alpha"]
    if len(e["mechanisms"]) > 1:
        parts = ", ".join(f"mechanism {m['mechid']} gets {_pct(m['share'])}" for m in e["mechanisms"])
        out.append(f"Subnet {x.netuid} runs {len(e['mechanisms'])} mechanisms with separate weights: {parts}. "
                   f"The explanation above is mechanism {mech}, which carries the most emission; the alpha below counts all of them.")
    if is_val:
        d = e["dividends"]
        exact = "replayed bit for bit from its bonds" if e["dividends_exact"] else f"replay {_inc(d)}, chain {_inc(e['chain_dividends'])}"
        src = "; ".join(f"UID {t['uid']} ({_pct(t['part'])})" for t in e["dividend_sources"][:3])
        out.append(f"It earned {_inc(e['chain_dividends'])} of this epoch's validator dividends ({exact}). "
                   f"Dividends follow its bonds, a moving average of the weights it set, times what each miner earned"
                   + (f"; most came from {src}." if src else "."))
    if a > 0:
        out.append(f"The chain recorded {_alpha(a * RAO)} α of emission for this UID at this epoch (one epoch every {e['blocks_per_epoch']:,} blocks, about {per_day:.0f} a day).")
    elif not is_val:
        pos = e["prune_position"]
        if e["immune"]:
            out.append(f"It is still in immunity until block {e['immunity_ends']:,} ({e['immunity_period']:,}-block immunity period), so it cannot be deregistered yet.")
        elif pos is not None:
            out.append(f"It is out of immunity and paid 0 α, so it is number {pos} of {e['prune_pool']} in line to be replaced when a new key registers "
                       "(lowest emission goes first, then the oldest registration).")
    return out


def what_if_alpha(e: dict | None, before: float, after: float, mech: int = 0) -> dict:
    """Turn a what-if share into alpha per epoch and per day using this epoch's miner pool (main mechanism)."""
    if not e:
        return {}
    share = next((m["share"] for m in e["mechanisms"] if m["mechid"] == mech), 1.0)
    pool = e["miner_pool_alpha"] * share
    return {"alpha_before": before * pool, "alpha_after": after * pool, "alpha_per_day_after": after * pool * e["epochs_per_day"],
            "alpha_per_day_before": before * pool * e["epochs_per_day"]}
