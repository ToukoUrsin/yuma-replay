"""The why engine behind `yuma why`: why did this UID's pay change (or why is it zero)?

Checks run cheapest first, each with its proof:
  (a) registration: not registered, deregistered, the UID changed hands, the hotkey moved to another UID
  (b) immunity / just registered (context; no epoch since registration ends the analysis)
  (c) who weights you at epoch E: no active permitted validator weights the UID, or its weights are masked
      (outdated: set before the UID's registration; validator inactive), or clipped to the stake-weighted consensus
  (d) a pay change between two blocks: bisect to the epoch E2 where it changed, replay E1 and E2, check the
      replays against what the chain stored, then replay E2 with single inputs set back to their E1 values
      (each validator's weight row with its last_update, each validator's stake, changed hyperparameters, the
      runtime) and report how much of the change each restores, to the u16 (and the rao on the native engine),
      the greedy set that restores >= 90%, and the extrinsic that changed each input (set_weights, or the
      commit-reveal reveal and the commits it consumed)
  (e) cause classes beyond a validator's row: hyperparameter (owner/sudo) change, runtime upgrade, activity
      cutoff, consensus clipping (with run_epoch.rs file:line from the native trace), ghost commit (an older
      commit-reveal commit revealed after a newer one and overwrote it)

The engine is subtensor's own epoch code (yumareplay.native, the runner built at the runtime's git tag) whenever a
runner exists for the spec that ran the epoch; otherwise the python yumareplay port, and the verdict says which one
ran and how many UIDs of the replay equal what the chain stored.
"""
from __future__ import annotations

import copy
import json
import re
import sys
import time
from pathlib import Path

import numpy as np

from . import crmask
from . import native as N
from .whydata import Archive, CacheMiss, ss58, ss58_pub
from .whytrace import uid_trace
from .yuma import U16, EpochInputs, chain_u16, run_epoch

SCHEMA = "yuma-why/1"
DEFAULT_WINDOW = 7 * 7200          # blocks searched back from --to when --from is not given (about 7 days)
TARGET = 0.9                       # greedy set stops at this restored share
GREEDY_POOL = 24
GREEDY_STEPS = 8
# One drop rule everywhere (search, pinned epochs, verdicts, pages, API, CLI, README; scripts/index/merge.py's rule): a
# stored value (Incentive, or Dividends for a validator) counts as dropped when it falls by more than MAJOR_REL from one
# epoch to the next, from at least MAJOR_MIN_U16. DROP_RULE is the one sentence every text uses for it.
MAJOR_REL, MAJOR_MIN_U16 = 0.30, 1000
DROP_RULE = "a fall of more than 30% from one epoch to the next, from at least 1,000 u16"
MIN_REL_DROP = VAL_MIN_DROP = MAJOR_REL   # kept as names for callers: both are the one rule now
MIN_U16_DROP = 10                  # a pinned epoch whose value fell by less than this (u16 of 65,535) did not fall: rounding
TINY_W = 5e-5                      # a weight below this share of a validator's row (about 3/65,535) does not count
MATERIAL_STAKE = 0.01              # a UID with a validator permit and at least this share of stored stake weight is asked
                                   # about as a validator (its dividends), whatever incentive its own self-weight brings it
STAKE_NOTE = ("Stake weight in this first read is the StakeWeight the chain stored, shared over permitted validators; the proof "
              "uses the epoch's active stake, which leaves out validators past the activity cutoff, so the same validator "
              "can hold a larger share there.")

# Hyperparameters (subnet-keyed and global) whose change between E1 and E2 is tried as a single input on the native
# engine. Everything else keyed by the subnet is chain state that moves every block (emission, prices, outputs).
HYPER_NETUID = ("Kappa", "ActivityCutoff", "ActivityCutoffFactorMilli", "ImmunityPeriod", "MaxWeightsLimit",
                "MinAllowedWeights", "MaxAllowedValidators", "BondsMovingAverage", "BondsPenalty", "BondsResetOn",
                "LiquidAlphaOn", "Yuma3On", "AlphaValues", "LiquidAlphaConsensusMode", "AlphaSigmoidSteepness", "Rho",
                "CommitRevealWeightsEnabled", "RevealPeriodEpochs", "Tempo", "MechanismCountCurrent",
                "MechanismEmissionSplit", "SubnetEpochConsensus", "MaxAllowedUids", "MinNonImmuneUids",
                "ImmuneOwnerUidsLimit", "SubnetOwnerHotkey")
HYPER_GLOBAL = ("TaoWeight", "MinActivityCutoff", "StakeThreshold")
NOT_STAKE_ITEMS = {"Uids", "Keys", "Axons", "Prometheus", "NeuronCertificates", "AssociatedEvmAddress", "Owner",
                   "OwnedHotkeys", "Delegates", "IdentitiesV2", "LastHotkeySwapOnNetuid", "HotkeySuccessor",
                   "HotkeyRoot", "LastTxBlock", "LastTxBlockDelegateTake", "LastTxBlockChildKeyTake"}


def _fmt(n) -> str:
    return f"{int(n):,}"


def _pct(x) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


NOTHING = 0.0005   # a restored share under this rounds to 0.0%: said as "none of it", never "0.0%"


def _alone(x) -> str:
    """What one input brings back alone, in words when it is nothing."""
    return "nothing" if (x or 0) < NOTHING else _pct(x)


def best_alone_words(x) -> str:
    """The best single input's share, as the multi-input verdicts say it."""
    return "no single change brings any of it back" if (x or 0) < NOTHING else f"the best one alone restores {_pct(x)}"


def rao_gap(rao, chain_rao, restored, E1=None) -> str:
    """", 63 rao under epoch E1's pay (less than one u16 unit)": said next to a share that rounds to 100% when the
    undo's rao is not the chain's E1 rao, so "100%" never hides a rao difference on a page that says "to the rao"."""
    if rao is None or chain_rao is None or restored is None or rao == chain_rao or f"{100 * restored:.1f}" != "100.0":
        return ""
    d = int(rao) - int(chain_rao)
    return (f": {abs(d):,} rao {'over' if d > 0 else 'under'} " + (f"epoch {E1:,}'s pay" if E1 else "the pay before the drop")
            + ", within the same u16")


def _short(hk: str) -> str:
    return hk[:6] + "…" + hk[-4:] if hk and len(hk) > 12 else (hk or "")


def _vecbytes(vals, width) -> str:
    return (N.enc_compact(len(vals)) + b"".join(int(v).to_bytes(width, "little") for v in vals)).hex()


def _decode_val(d: dict, name: str, hexv: str | None):
    if hexv is None:
        return None
    t = d["items"].get(name, {}).get("value", "")
    b = bytes.fromhex(hexv)
    if t == "bool":
        return bool(b[0]) if b else None
    if t in N._INT:
        return int.from_bytes(b, "little")
    if t == "AccountId32" and len(b) == 32:
        return ss58(b.hex())
    return "0x" + hexv[:40] + ("…" if len(hexv) > 40 else "")


# ================================================================================================ views
def view_from_python(x: EpochInputs, uid: int) -> dict:
    """Who weights `uid` at this epoch, from the python engine."""
    r = run_epoch(x)
    n = x.n
    hk = x.meta.get("hotkeys") or [""] * n
    vals = []
    for v in range(n):
        raw_row = x.weights.get(v, {})
        if not (x.validator_permit[v] or r.stake[v] > 0 or raw_row):
            continue
        if not (x.validator_permit[v] or r.stake[v] > 0):
            continue
        rs = sum(raw_row.values())
        vals.append({"uid": v, "hotkey": hk[v], "stake_share": float(r.stake[v]), "permit": bool(x.validator_permit[v]),
                     "active": bool(r.active[v]), "last_update": int(x.last_update[v]),
                     "n_weighted": sum(1 for u, w in raw_row.items() if w > 0 and u != v),
                     "w_raw_on_uid": (raw_row.get(uid, 0.0) / rs) if rs > 0 else 0.0,
                     "w_on_uid": float(r.W[v, uid]) if uid < n else 0.0,
                     "outdated_on_uid": bool(r.outdated[v, uid]) if uid < n else False,
                     "clipped_on_uid": float(r.Wc[v, uid]) if uid < n else 0.0})
    return {"n": n, "block": x.block, "kappa": x.kappa, "activity_cutoff": x.activity_cutoff,
            "uid_registered_at": int(x.block_at_registration[uid]) if uid < n else None,
            "consensus_uid": float(r.consensus[uid]) if uid < n else 0.0,
            "incentive_uid": float(r.incentive[uid]) if uid < n else 0.0,
            "incentive_u16_uid": int(r.incentive_u16[uid]) if uid < n else 0,
            "validators": vals, "src": {}}


def _trace_named(text: str) -> dict:
    out = {}
    for f, ln, msg in N.trace_records(text):
        if "run_epoch.rs" not in f:
            continue
        name, sep, val = msg.partition(": ")
        if not sep or name in out:
            continue
        out[name] = (f"{f.split('/')[-1]}:{ln}", val)
    return out


def view_from_trace(text: str, d: dict, uid: int) -> dict:
    """The same view from the native runner's log trace (values as subtensor's epoch logged them, with file:line)."""
    n = d["flags"]["n"]
    named = _trace_named(text)

    def get(name):
        if name not in named:
            return None, None
        src, val = named[name]
        return src, N._pyval(val)

    src = {}
    s_st, stake = get("Active Stake"); src["active_stake"] = s_st
    s_in, inactive = get("Inactive"); src["inactive"] = s_in
    s_p, permits = get("new_validator_permits"); src["permits"] = s_p
    s_w, wraw = get("Weights"); src["weights_raw"] = s_w
    s_wo, wout = get("Weights (permit+diag+outdate)"); src["weights_outdate_mask"] = s_wo
    s_wpd, wpd = get("Weights (permit+diag)"); src["weights_permit_diag"] = s_wpd
    s_wn, wn = get("Weights (mask+norm)"); src["weights_norm"] = s_wn
    s_c, cons = get("Consensus"); src["consensus"] = s_c
    crm = [(f, ln) for f, ln, msg in N.trace_records(text) if "Commit-reveal column mask" in msg]
    if crm:
        src["cr_mask"] = f"{crm[0][0].split('/')[-1]}:{crm[0][1]}"
    s_cl, clip = get("Clipped Weights"); src["clipped"] = s_cl
    s_i, inc = get("Incentive (=Rank)"); src["incentive"] = s_i
    s_lu, lu = get("Last update"); s_reg, reg = get("Block at registration")
    ac = named.get("activity_cutoff", (None, None))[1]

    def rowmap(m, v):
        if not isinstance(m, list) or v >= len(m) or not isinstance(m[v], list):
            return {}
        return {int(e[0]): float(e[1]) for e in m[v] if isinstance(e, list) and len(e) == 2}

    hks = [ss58(h) if h else "" for h in d.get("hotkeys", [])]
    try:
        pend = crmask.pending_commit_blocks(d) if d["flags"].get("commit_reveal") else {}
    except Exception:  # noqa: BLE001 - an older dump without the commit maps
        pend = {}
    vals = []
    for v in range(n):
        st = float(stake[v]) if isinstance(stake, list) and v < len(stake) else 0.0
        pm = bool(permits[v]) if isinstance(permits, list) and v < len(permits) else False
        if not (st > 0 or pm):
            continue
        raw = rowmap(wraw, v)
        rs = sum(raw.values())
        vals.append({"uid": v, "hotkey": hks[v] if v < len(hks) else "", "stake_share": st, "permit": pm,
                     "active": not (bool(inactive[v]) if isinstance(inactive, list) and v < len(inactive) else False),
                     "last_update": int(lu[v]) if isinstance(lu, list) and v < len(lu) else None,
                     "n_weighted": sum(1 for u, w in raw.items() if w > 0 and u != v),
                     "w_raw_on_uid": (raw.get(uid, 0.0) / rs) if rs > 0 else 0.0,
                     "w_on_uid": rowmap(wn, v).get(uid, 0.0),
                     "w_u16_on_uid": int(raw.get(uid, 0)) if float(raw.get(uid, 0)).is_integer() else None,
                     "outdated_on_uid": rowmap(wpd, v).get(uid, 0.0) > 0 and rowmap(wout, v).get(uid, 0.0) == 0,
                     # survives the outdate mask, gone after the next step: the commit-reveal column mask removed it
                     "cr_masked_on_uid": bool(d["flags"].get("commit_reveal")) and rowmap(wout, v).get(uid, 0.0) > 0
                                         and rowmap(wn, v).get(uid, 0.0) == 0,
                     "clipped_on_uid": rowmap(clip, v).get(uid, 0.0), "pending_commit_block": pend.get(v)})
    ci = float(inc[uid]) if isinstance(inc, list) and uid < len(inc) else 0.0
    # the UID's own validator row: where its weights go, how much of them consensus clipping kept, its trust and bonds
    s_vt, vt = get("Validator Trust"); src["vtrust"] = s_vt
    s_dv, dv = get("Dividends"); src["dividends"] = s_dv
    s_eb, ema = get("Exponential Moving Average Bonds"); src["ema_bonds"] = s_eb
    wrow, crow = rowmap(wn, uid), rowmap(clip, uid)
    wsum, csum = sum(wrow.values()), sum(crow.values())
    at = lambda vecv: float(vecv[uid]) if isinstance(vecv, list) and uid < len(vecv) and isinstance(vecv[uid], (int, float)) else None
    lost = sorted(((m, w, crow.get(m, 0.0)) for m, w in wrow.items()), key=lambda t: -(t[1] - t[2]))
    me = {"stake_share": at(stake) or 0.0, "permit": bool(permits[uid]) if isinstance(permits, list) and uid < len(permits) else False,
          "active": not (bool(inactive[uid]) if isinstance(inactive, list) and uid < len(inactive) else False),
          "last_update": int(lu[uid]) if isinstance(lu, list) and uid < len(lu) else None,
          "vtrust": at(vt), "dividends": at(dv), "row_sum": wsum, "row_kept": csum,
          "clipped_share": (1 - csum / wsum) if wsum > 0 else None, "n_weighted": sum(1 for m, w in wrow.items() if w > 0 and m != uid),
          "bonds_sum": sum(rowmap(ema, uid).values()),
          "top_clipped": [{"uid": m, "w": w, "kept": c, "consensus": float(cons[m]) if isinstance(cons, list) and m < len(cons) else None}
                          for m, w, c in lost[:5] if w - c > 1e-9]}
    return {"self": me, "n": n, "block": d["epoch_block"], "kappa": (d["flags"].get("kappa") or 0) / U16,
            "activity_cutoff": int(ac) if str(ac or "").isdigit() else ac,
            "uid_registered_at": int(reg[uid]) if isinstance(reg, list) and uid < len(reg) else None,
            "consensus_uid": float(cons[uid]) if isinstance(cons, list) and uid < len(cons) else 0.0,
            "incentive_uid": ci, "validators": vals, "src": src}


# ================================================================================================ engines
class PythonEngine:
    """yumareplay's python port of the epoch (incentive side)."""
    kind = "python"

    def __init__(self, x1: EpochInputs | None, x2: EpochInputs):
        self.x1, self.x2 = x1, x2
        self.label = "python yumareplay"

    @staticmethod
    def check(x: EpochInputs) -> dict:
        r, q = run_epoch(x).incentive_u16, chain_u16(x)
        m = min(len(r), len(q))
        eq = int((r[:m] == q[:m]).sum())
        return {"engine": "python", "uids_equal": eq, "uids": x.n, "exact": eq == x.n and m == x.n,
                "what": "incentive u16 per UID"}

    def u16(self, x: EpochInputs, uid: int) -> int:
        return int(run_epoch(x).incentive_u16[uid])

    def chain_u16(self, x, uid):
        return int(chain_u16(x)[uid])

    def apply(self, inputs) -> EpochInputs:
        y = copy.deepcopy(self.x2)
        x1 = self.x1
        for kind, key in inputs:
            if kind == "row":
                if key in x1.weights: y.weights[key] = dict(x1.weights[key])
                else: y.weights.pop(key, None)
                y.last_update[key] = x1.last_update[key]
            elif kind == "stake":
                y.stake[key] = x1.stake[key]; y.validator_permit[key] = x1.validator_permit[key]
            elif kind == "hyper" and key == "Kappa":
                y.kappa = x1.kappa
            elif kind == "hyper" and key == "ActivityCutoff":
                y.activity_cutoff = x1.activity_cutoff
        return y

    def run(self, inputs, uid) -> dict:
        return {"u16": self.u16(self.apply(inputs), uid), "rao": None}

    def candidates(self, uid) -> list[dict]:
        x1, x2 = self.x1, self.x2
        r1, r2 = run_epoch(x1), run_epoch(x2)
        hk1, hk2 = x1.meta["hotkeys"], x2.meta["hotkeys"]
        n = min(x1.n, x2.n)
        out = []
        for v in range(n):
            if hk1[v] != hk2[v] or not (r1.stake[v] > 0 or r2.stake[v] > 0):
                continue
            w1, w2 = x1.weights.get(v, {}), x2.weights.get(v, {})
            if w1 != w2 or x1.last_update[v] != x2.last_update[v]:
                out.append({"input": ("row", v), "validator": v, "hotkey": hk2[v], "row_changed": w1 != w2,
                            "lu_E1": x1.last_update[v], "lu_E2": x2.last_update[v],
                            "w_uid_E1": _norm(w1, uid), "w_uid_E2": _norm(w2, uid),
                            "stake_share_E1": float(r1.stake[v]), "stake_share_E2": float(r2.stake[v]),
                            "active_E1": bool(r1.active[v]), "active_E2": bool(r2.active[v])})
            if x1.stake[v] != x2.stake[v] or x1.validator_permit[v] != x2.validator_permit[v]:
                out.append({"input": ("stake", v), "validator": v, "hotkey": hk2[v],
                            "stake_share_E1": float(r1.stake[v]), "stake_share_E2": float(r2.stake[v]),
                            "permit_E1": bool(x1.validator_permit[v]), "permit_E2": bool(x2.validator_permit[v])})
        if x1.kappa != x2.kappa:
            out.append({"input": ("hyper", "Kappa"), "name": "Kappa", "E1": x1.kappa, "E2": x2.kappa})
        if x1.activity_cutoff != x2.activity_cutoff:
            out.append({"input": ("hyper", "ActivityCutoff"), "name": "ActivityCutoff", "E1": x1.activity_cutoff, "E2": x2.activity_cutoff})
        return out


def _norm(row: dict, uid: int) -> float:
    s = sum(row.values())
    return row.get(uid, 0.0) / s if s > 0 else 0.0


class NativeEngine:
    """subtensor's own epoch (pallet-subtensor at the runtime's git tag) on raw recorded storage."""
    kind = "native"

    def __init__(self, arch: Archive, d1: dict | None, d2: dict, tag2: str, tag1: str | None):
        self.arch, self.d1, self.d2, self.tag2, self.tag1 = arch, d1, d2, tag2, tag1
        self.idx = d2["mech_idx"][0]
        self.label = f"subtensor {tag2} (native Rust epoch)"
        self.base2 = self.base(d2, tag2)
        self.base1 = self.base(d1, tag1) if d1 is not None and tag1 and have_runner(tag1) else None
        self.budget_line = self._budget_line(d2, self.base2)
        self._prefix_name = {it["prefix"][2:]: nm for nm, it in d2["items"].items()}
        self.metric = "incentive"          # "dividends": run() answers a validator's Dividends (yuma why on a validator UID)

    @staticmethod
    def _budget_line(d, base):
        b = d["budgets"]
        return f"budgets {b['miner']} {max(0, b['local'] + base['budget_delta_rao'])} {b['root']}"

    def _key(self, d, tag, ov, trace=False):
        return {"netuid": d["netuid"], "E": d["epoch_block"], "read_at": d.get("read_at"), "tag": tag, "ov": ov, "trace": trace}

    def base(self, d, tag) -> dict:
        def go():
            o = N.run_pinned(d, tag)
            c = N.compare(d, o)
            idx = str(d["mech_idx"][0])
            inc = N.vec("0x" + o["out"].get(f"Incentive[{d['mech_idx'][0]}]", ""), 2) or []
            vi = c["vectors"].get(f"Incentive[{d['mech_idx'][0]}]", {})
            ev = c["events"].get(idx, {})
            return {"budget_delta_rao": o["budget_delta_rao"], "byte_exact": c["byte_exact"],
                    "vectors_equal": c["vectors_equal"], "vectors_total": c["vectors_total"],
                    "bonds_equal": c["bonds_equal"], "payouts_equal": c["payouts_equal"],
                    "incentive_uids_differ": vi.get("entries_differ", 0), "n": d["flags"]["n"],
                    "payout_uids_equal": ev.get("uids_equal"), "payout_uids": ev.get("uids"),
                    "inc": inc, "rao": o["events"].get(idx), "epoch_ms": o["epoch_ms"], "wall_ms": o["wall_ms"]}
        return self.arch.run_memo(self._key(d, tag, ["base-pinned"]), go)

    def check(self, which: int) -> dict | None:
        b = self.base2 if which == 2 else self.base1
        if b is None:
            return None
        n = b["n"]
        return {"engine": "native", "tag": self.tag2 if which == 2 else self.tag1,
                "uids_equal": n - b["incentive_uids_differ"], "uids": n, "exact": b["byte_exact"],
                "vectors_equal": b["vectors_equal"], "vectors_total": b["vectors_total"], "bonds_equal": b["bonds_equal"],
                "payout_uids_equal": b["payout_uids_equal"], "payout_uids": b["payout_uids"],
                "budget_delta_rao": b["budget_delta_rao"],
                "what": "every stored epoch output vector byte for byte, Bonds rows, miner payouts to the rao"}

    def view(self, d, tag, uid) -> dict:
        def go():
            ov = [self._budget_line(d, self.base(d, tag))]
            o = N.run(d, tag, ov, trace=True)
            text = Path(o["trace_path"]).read_text()
            v = view_from_trace(text, d, uid)
            v["trace"] = uid_trace(text, d["flags"]["n"], uid)   # this UID's steps through run_epoch.rs (hosted drill-down)
            return v
        return self.arch.run_memo(self._key(d, tag, [f"view2-uid-{uid}"], True), go)

    def vview(self, d, tag, uid) -> dict:
        """view() for a validator UID: the same trace, plus the UID's own row through run_epoch.rs (where its weights
        and bonds go) instead of its column."""
        def go():
            ov = [self._budget_line(d, self.base(d, tag))]
            o = N.run(d, tag, ov, trace=True)
            text = Path(o["trace_path"]).read_text()
            v = view_from_trace(text, d, uid)
            v["trace"] = uid_trace(text, d["flags"]["n"], uid, row=True)
            return v
        return self.arch.run_memo(self._key(d, tag, [f"vview-uid-{uid}"], True), go)

    def vout(self, d, tag, ov=None) -> dict:
        """One run's Dividends and ValidatorTrust vectors (u16) and each hotkey's validator emission (rao) from the
        epoch's return value. The Emission vector those rao sum into is part of the byte-exact check."""
        ov = list(ov) if ov is not None else [self._budget_line(d, self.base(d, tag))]

        def go():
            o = N.run(d, tag, ov)
            return {"div": N.vec("0x" + o["out"].get("Dividends", ""), 2) or [],
                    "vt": N.vec("0x" + o["out"].get("ValidatorTrust", ""), 2) or [],
                    "emit_v": {h: int(v[1]) for h, v in o["emit"].items()}}
        return self.arch.run_memo(self._key(d, tag, ov + ["dividends"]), go)

    def vrun(self, inputs, uid) -> dict:
        ov, tag = self.overrides(inputs)
        r = self.vout(self.d2, tag, ov)
        hk = self.d2["hotkeys"][uid] if uid < len(self.d2["hotkeys"]) else None
        return {"u16": r["div"][uid] if uid < len(r["div"]) else 0, "rao": r["emit_v"].get(hk),
                "vtrust": r["vt"][uid] if uid < len(r["vt"]) else None}

    def bonds_candidates(self, uid) -> list[dict]:
        """The validator's own Bonds row (the EMA the epoch before wrote) as one more input to undo."""
        if self.d1 is None:
            return []
        k = N.storage_key(self.d2, "Bonds", (self.idx, uid))
        a, b = self.d1["kv"].get(k), self.d2["kv"].get(k)
        if a == b:
            return []
        s = lambda h: sum(w for _, w in N.pairs("0x" + h)) if h else 0
        return [{"input": ("bonds", uid), "validator": uid, "hotkey": ss58(self.d2["hotkeys"][uid]),
                 "bonds_u16_sum_E1": s(a), "bonds_u16_sum_E2": s(b)}]

    # ---- overrides
    def _lu_key(self):
        return N.storage_key(self.d2, "LastUpdate", (self.idx,))

    def overrides(self, inputs) -> tuple[list[str], str]:
        d1, d2 = self.d1, self.d2
        raw, dele, tag = {}, [], self.tag2
        lu_k = self._lu_key()
        lu = None
        for kind, key in inputs:
            if kind == "row":
                k = N.storage_key(d2, "Weights", (self.idx, key))
                v1 = d1["kv"].get(k)
                if v1 is None: dele.append(k)
                else: raw[k] = v1
                if lu is None:
                    lu = N.vec("0x" + d2["kv"].get(lu_k, "00"), 8) or []
                lu1 = N.vec("0x" + d1["kv"].get(lu_k, "00"), 8) or []
                if key < len(lu) and key < len(lu1):
                    lu[key] = lu1[key]
            elif kind == "stake":
                for k in self.hotkey_keys(key):
                    v1 = d1["kv"].get(k)
                    if v1 is None: dele.append(k)
                    else: raw[k] = v1
            elif kind == "bonds":
                k = N.storage_key(d2, "Bonds", (self.idx, key))
                v1 = d1["kv"].get(k)
                if v1 is None: dele.append(k)
                else: raw[k] = v1
            elif kind == "hyper":
                k = self.hyper_key(key)
                v1 = d1["kv"].get(k)
                if v1 is None: dele.append(k)
                else: raw[k] = v1
            elif kind == "runtime":
                tag = self.tag1
        if lu is not None:
            raw[lu_k] = _vecbytes(lu, 8)
        ov = N.make_overrides(d2, raw=raw, delete=dele) + [self.budget_line]
        return ov, tag

    def run(self, inputs, uid) -> dict:
        if self.metric == "dividends":
            return self.vrun(inputs, uid)
        ov, tag = self.overrides(inputs)

        def go():
            o = N.run(self.d2, tag, ov)
            inc = N.vec("0x" + o["out"].get(f"Incentive[{self.idx}]", ""), 2) or []
            return {"inc": inc, "rao": o["events"].get(str(self.idx))}
        r = self.arch.run_memo(self._key(self.d2, tag, ov), go)
        rao = r["rao"][uid] if r.get("rao") and uid < len(r["rao"]) else None
        return {"u16": r["inc"][uid] if uid < len(r["inc"]) else 0, "rao": rao}

    def hotkey_keys(self, v) -> list[str]:
        h1 = self.d1["hotkeys"][v] if v < len(self.d1["hotkeys"]) else None
        h2 = self.d2["hotkeys"][v] if v < len(self.d2["hotkeys"]) else None
        if not h2 or h1 != h2:
            return []
        out = []
        for k in set(self.d1["kv"]) | set(self.d2["kv"]):
            nm = self._prefix_name.get(k[2:66])
            if nm is None or nm in NOT_STAKE_ITEMS or "AccountId32" not in self.d2["items"][nm]["params"]:
                continue
            if h2 in k[66:] and self.d1["kv"].get(k) != self.d2["kv"].get(k):
                out.append(k)
        return sorted(out)

    def hyper_key(self, name):
        it = self.d2["items"][name]
        if not it["params"]:
            return N.storage_key(self.d2, name, ())
        return N.storage_key(self.d2, name, (self.idx,) if it["params"][0] == "NetUidStorageIndex" else (self.d2["netuid"],))

    def candidates(self, uid, view1, view2) -> list[dict]:
        d1, d2 = self.d1, self.d2
        n = min(d1["flags"]["n"], d2["flags"]["n"])
        st1 = {v["uid"]: v for v in (view1 or {}).get("validators", [])}
        st2 = {v["uid"]: v for v in view2.get("validators", [])}
        perm1 = N.vec("0x" + d1["kv"].get(N.storage_key(d1, "ValidatorPermit", (d1["netuid"],)), "00"), 1) or []
        perm2 = N.vec("0x" + d2["kv"].get(N.storage_key(d2, "ValidatorPermit", (d2["netuid"],)), "00"), 1) or []
        lu_k = self._lu_key()
        lu1 = N.vec("0x" + d1["kv"].get(lu_k, "00"), 8) or []
        lu2 = N.vec("0x" + d2["kv"].get(lu_k, "00"), 8) or []
        out = []
        for v in range(n):
            if not d2["hotkeys"][v] or d1["hotkeys"][v] != d2["hotkeys"][v]:
                continue
            relevant = (v in st1 or v in st2 or (v < len(perm1) and perm1[v]) or (v < len(perm2) and perm2[v]))
            if not relevant:
                continue
            k = N.storage_key(d2, "Weights", (self.idx, v))
            r1, r2 = d1["kv"].get(k), d2["kv"].get(k)
            l1 = lu1[v] if v < len(lu1) else None
            l2 = lu2[v] if v < len(lu2) else None
            hk = ss58(d2["hotkeys"][v])
            s1 = st1.get(v, {}).get("stake_share", 0.0); s2 = st2.get(v, {}).get("stake_share", 0.0)
            if r1 != r2 or l1 != l2:
                w1 = dict(N.pairs("0x" + r1) if r1 else []); w2 = dict(N.pairs("0x" + r2) if r2 else [])
                out.append({"input": ("row", v), "validator": v, "hotkey": hk, "row_changed": r1 != r2,
                            "lu_E1": l1, "lu_E2": l2, "w_uid_E1": _norm(w1, uid), "w_uid_E2": _norm(w2, uid),
                            "w_uid_u16_E1": w1.get(uid, 0), "w_uid_u16_E2": w2.get(uid, 0),
                            "stake_share_E1": s1, "stake_share_E2": s2,
                            "active_E1": st1.get(v, {}).get("active"), "active_E2": st2.get(v, {}).get("active")})
            if self.hotkey_keys(v):
                out.append({"input": ("stake", v), "validator": v, "hotkey": hk, "stake_share_E1": s1, "stake_share_E2": s2,
                            "permit_E1": bool(perm1[v]) if v < len(perm1) else None, "permit_E2": bool(perm2[v]) if v < len(perm2) else None})
        for name in HYPER_NETUID + HYPER_GLOBAL:
            if name not in d2["items"] or name not in d1["items"]:
                continue
            k = self.hyper_key(name)
            a, b = d1["kv"].get(k), d2["kv"].get(k)
            if a != b:
                out.append({"input": ("hyper", name), "name": name, "E1": _decode_val(d1, name, a), "E2": _decode_val(d2, name, b)})
        if self.tag1 and self.tag1 != self.tag2 and N.runner_path(self.tag1).exists():
            out.append({"input": ("runtime", self.tag1), "name": f"runtime {self.tag2} -> {self.tag1}",
                        "spec_E1": d1["spec_E-1"], "spec_E2": d2["spec_E-1"]})
        return out


def have_runner(tag: str) -> bool:
    """A native runner for `tag` is here or was just fetched from the release (sha256-checked)."""
    try:
        N.ensure_runner(tag)
        return True
    except N.RunnerUnavailable:
        return False


FALLBACK = "PYTHON FALLBACK, not subtensor's code"


# ================================================================================================ chain facts
def _attr_has(e: dict, *needles) -> bool:
    return all(str(x) in e["attrs"] for x in needles)


def weights_row(arch: Archive, netuid: int, v: int, block: int) -> tuple:
    return tuple(sorted((int(a), int(w)) for a, w in (arch.storage("Weights", [netuid, v], block) or [])))


def commits(arch: Archive, netuid: int, hk: str, block: int) -> set:
    out = set()
    for key, val in arch.storage_map("TimelockedWeightCommits", [netuid], block):
        for c in val or []:
            if c and str(c[0]) == hk:
                out.add((int(key), int(c[1]), int(c[3]) if len(c) > 3 else None))
    return out


def find_change(pred, lo: int, hi: int) -> tuple[int, int]:
    """Smallest block b in (lo, hi] with pred(b) true, given pred(lo) false and pred(hi) true. Returns (b, probes)."""
    k = 0
    while hi - lo > 1:
        mid = (lo + hi) // 2; k += 1
        if pred(mid): hi = mid
        else: lo = mid
    return hi, k


def _last_update_change(arch: Archive, netuid: int, v: int, lo: int, hi: int, pred) -> tuple[int, int]:
    """find_change(pred, lo, hi) for a validator's weight row, trying its LastUpdate block first: the block of its
    last set_weights / reveal up to hi is the change block when pred holds there and not one block before (2 reads
    instead of ~9 bisection probes)."""
    try:
        lu = arch.vec("LastUpdate", [netuid], hi)
        b = int(lu[v]) if v < len(lu) else 0
        if lo < b <= hi and pred(b) and not pred(b - 1):
            return b, 2
    except Exception:  # noqa: BLE001 - fall back to bisection
        pass
    return find_change(pred, lo, hi)


GHOST_GAP = 40  # blocks: two reveals of one validator this close together are checked for a drand round inversion


def ghost_for_validator(arch: Archive, netuid: int, v: int, hk: str, E: int) -> dict | None:
    """Ghost commit by drand round inversion, seen from the validator: inside the tempo before epoch E, one of its reveals
    came from an OLDER commit than the reveal just before it, so its newest weights were live only between the two
    reveals (s8 spike). The commits pending at the previous epoch E0 and gone at E were revealed (or expired) in between;
    each one's reveal block is found by bisection on the pending-commit map (a reveal does not touch LastUpdate)."""
    E0 = arch.last_epoch(netuid, E - 1)
    left = sorted(commits(arch, netuid, hk, E0) - commits(arch, netuid, hk, E), key=lambda c: c[1])
    rev = []
    for c in left[:6]:
        blk, _ = find_change(lambda b, c=c: c not in commits(arch, netuid, hk, b), E0, E)
        rev.append({"commit_block": c[1], "reveal_round": c[2], "revealed_at": blk})
    out = {"window": [E0, E], "reveals": rev, "is_ghost": False}
    hits = []
    order = sorted(rev, key=lambda r: (r["revealed_at"], r["commit_block"]))
    for r1, r2 in zip(order, order[1:]):
        if r1["commit_block"] > r2["commit_block"] and r2["revealed_at"] > r1["revealed_at"] and \
                r2["revealed_at"] - r1["revealed_at"] <= GHOST_GAP:
            b1, b2 = r1["revealed_at"], r2["revealed_at"]
            hits.append({"revealed_newest_at": b1, "overwritten_at": b2, "newest_row_live_blocks": b2 - b1,
                         "newest_commit_block": r1["commit_block"], "newest_round": r1["reveal_round"],
                         "older_commit_block": r2["commit_block"], "older_round": r2["reveal_round"],
                         "newest_row_differs": weights_row(arch, netuid, v, b1) != weights_row(arch, netuid, v, b2),
                         "extrinsics_newest": commit_extrinsic(arch, netuid, hk, r1["commit_block"]),
                         "extrinsics_older": commit_extrinsic(arch, netuid, hk, r2["commit_block"])})
    if not hits:
        k = len(rev)
        out["text"] = (f"no weight commit was revealed in blocks {E0 + 1:,}..{E:,}, so there is no reveal order to check" if not k
                       else f"its one reveal in blocks {E0 + 1:,}..{E:,} could not overwrite a newer one" if k == 1
                       else f"checked its {k} reveals in blocks {E0 + 1:,}..{E:,}: each came in commit order")
        return out
    h = hits[-1]
    rows_e = weights_row(arch, netuid, v, E)
    out.update(is_ghost=True, ghosts=hits, row_at_epoch_from_older=rows_e == weights_row(arch, netuid, v, h["overwritten_at"]),
               newest_row_live_blocks=h["newest_row_live_blocks"])
    tail = (f", and epoch {E:,} used the older weights" if out["row_at_epoch_from_older"] else
            f"; a later reveal changed the row again before epoch {E:,}")
    out["text"] = (f"your newest weights (commit at block {h['newest_commit_block']:,}, drand round {h['newest_round']:,}) were revealed "
                   f"at block {h['revealed_newest_at']:,} and live for {h['newest_row_live_blocks']} blocks: at block "
                   f"{h['overwritten_at']:,} your OLDER commit (block {h['older_commit_block']:,}, round {h['older_round']:,}, a later "
                   f"round) was revealed and overwrote them" + tail)
    return out


def commit_extrinsic(arch: Archive, netuid: int, hk: str, cb: int) -> list[str]:
    return [f"{cb}-{e['xt']}" for e in arch.events(cb)
            if e["module"] == "SubtensorModule" and "Commit" in (e["event"] or "") and hk in e["attrs"]
            and (f", {netuid}," in e["attrs"] or f"({netuid}," in e["attrs"] or f"'netuid': {netuid}" in e["attrs"])]


REVEAL_EVENTS = ("TimelockedWeightsRevealed", "CRV3WeightsRevealed", "WeightsRevealed")


def epoch_order(arch: Archive, netuid: int, hk: str, blk: int) -> dict | None:
    """Where validator hk's reveal at block blk sits against the subnet's epoch that ran in the same block, read from the
    block's own events in order: the index of the reveal event and of the epoch's IncentiveAlphaEmittedToMiners event for
    the subnet. A reveal before the epoch's event was in the state that epoch read. None when the block has not both."""
    def read():
        from bittensor._generated import storage as S
        out = []
        for i, e in enumerate(arch.st.at(blk).query(S.System.Events, []) or []):
            eid = e.get("event_id")
            if e.get("module_id") == "SubtensorModule" and (eid in REVEAL_EVENTS or eid == "IncentiveAlphaEmittedToMiners"):
                out.append([i, str(e.get("phase")), e.get("extrinsic_idx"), eid, str(e.get("attributes"))[:160]])
        return out
    evs = arch.cached(f"evo|{blk}", read)
    rev = [e for e in evs if e[3] in REVEAL_EVENTS and e[4].startswith(f"({netuid}, ") and hk in e[4]]
    ep = [e for e in evs if e[3] == "IncentiveAlphaEmittedToMiners" and re.search(rf"'netuid': {netuid}\b", e[4])]
    if not rev or not ep:
        return None
    r, p = rev[-1], ep[0]
    return {"block": blk, "reveal_event": r[0], "reveal_phase": r[1], "reveal_extrinsic": r[2], "epoch_event": p[0],
            "epoch_phase": p[1], "before_epoch": r[0] < p[0]}


def mark_same_block(arch: Archive, netuid: int, hk: str, E2: int, changes: list[dict]) -> None:
    """Every reveal at block E2 (the epoch's own block) gets "epoch_order": its place against that epoch, read from the
    block's events (epoch_order). Offline without the events cached, or when the block lacks either event: no mark."""
    for c in changes:
        if c.get("block") == E2 and c.get("kind") == "reveal" and "epoch_order" not in c:
            try:
                o = epoch_order(arch, netuid, hk, E2)
            except Exception:  # noqa: BLE001 - best effort: offline, or the archive refused the events read
                o = None
            if o:
                c["epoch_order"] = o


def axon_info(arch: Archive, netuid: int, hk: str, block: int) -> dict:
    """The hotkey's axon as chain storage holds it at `block` (SubtensorModule.Axons): served or not, ip:port, the block
    it was last served at, protocol and version. A validator finds a miner to query only through this entry."""
    import ipaddress
    a = arch.storage("Axons", [netuid, hk], block)
    out = {"read_at": block, "served": False}
    if not a:
        return out
    ip, port = int(a.get("ip") or 0), int(a.get("port") or 0)
    try:
        ips = str(ipaddress.ip_address(ip)) if ip else None
    except ValueError:
        ips = None
    out.update(served=bool(ip and port), block=int(a.get("block") or 0) or None, ip=ips, port=port or None,
               ip_type=a.get("ip_type"), protocol=a.get("protocol"), version=a.get("version"))
    return out


def axon_words(ax: dict | None) -> str | None:
    """One plain line from axon_info."""
    if not ax:
        return None
    at = f" (chain storage at block {ax['read_at']:,})" if ax.get("read_at") else ""
    if ax.get("served"):
        return (f"Your axon was last served at block {ax['block']:,}: {ax['ip']}:{ax['port']}, protocol {ax.get('protocol')}, "
                f"version {ax.get('version')}{at}. Validators can find it, so check that it answers their requests.")
    if ax.get("block"):
        return (f"Your axon entry (last served at block {ax['block']:,}) has no IP and port{at}: validators cannot query you. "
                f"Serve your axon again with its IP and port.")
    return (f"No axon is served for this hotkey{at}: validators cannot query you. Serve your axon on chain with its IP and "
            f"port.")


def same_block_words(o: dict | None, tail: str = "") -> str:
    """"in the epoch's own block, before the epoch ran", only when the block's event order says so."""
    if not o:
        return ""
    return ("in the epoch's own block, before the epoch ran" if o.get("before_epoch") else
            "in the epoch's own block, after the epoch ran") + tail


MAX_ROW_CHANGES = 8   # set_weights / reveals listed per validator between E1 and E2


def _row_events(arch: Archive, netuid: int, v: int, hk: str, blk: int) -> list[dict]:
    return [e for e in arch.events(blk) if e["module"] == "SubtensorModule" and e["event"] in
            ("WeightsSet", "TimelockedWeightsRevealed", "CRV3WeightsRevealed", "WeightsRevealed")
            and (e["attrs"] == str((netuid, v)) or (e["attrs"].startswith(f"({netuid}, ") and hk in e["attrs"]))]


def _epoch_read_block(arch: Archive, netuid: int, v: int, E: int, cr: bool) -> int:
    """The block whose stored Weights row the epoch at block E used for validator v: the epoch runs at the start of
    block E, so a set_weights extrinsic inside block E comes after it (read E - 1); a commit-reveal reveal runs at
    the start of the block, before the epoch (read E)."""
    if cr:
        return E
    try:
        lu = arch.vec("LastUpdate", [netuid], E)
        return E - 1 if v < len(lu) and int(lu[v]) == E else E
    except Exception:  # noqa: BLE001
        return E


def row_changes(arch: Archive, netuid: int, v: int, hk: str, uid: int, E1: int, E2: int, cr: bool) -> dict:
    """Every block between the epochs where validator v's stored weight row changed (each set_weights or reveal), newest
    found first and listed oldest first, with its raw u16 weight on `uid` before -> after, the row sum after and the
    extrinsic, plus where the row the epoch E1 used came from (its LastUpdate block). The rows are read where each
    epoch read them (_epoch_read_block: a set_weights inside the epoch's own block comes after the epoch), so the
    values the evidence table shows at E1 and E2 are the first change's "before" and the last change's "after"."""
    row = lambda b: weights_row(arch, netuid, v, b)
    lo, end = _epoch_read_block(arch, netuid, v, E1, cr), _epoch_read_block(arch, netuid, v, E2, cr)
    r1 = row(lo)
    try:
        lu = arch.vec("LastUpdate", [netuid], lo)
        set_at = int(lu[v]) if v < len(lu) else None
    except Exception:  # noqa: BLE001
        set_at = None
    d1 = dict(r1)
    out = {"E1": E1, "E2": E2, "E1_read_at": lo, "E2_read_at": end, "e1_row_set_at": set_at or None, "e1_w_u16": d1.get(uid, 0),
           "e1_row_sum": sum(d1.values()), "changes": [], "complete": True}
    hi = end
    while hi > lo:
        rh = row(hi)
        try:  # LastUpdate names the newest set_weights up to hi, even one that sent the same row again
            lu = arch.vec("LastUpdate", [netuid], hi)
            lb = int(lu[v]) if v < len(lu) else 0
        except Exception:  # noqa: BLE001
            lb = 0
        if lo < lb <= hi and row(lb) == rh:
            blk = lb
        elif rh != r1:  # a change LastUpdate does not show (a reveal): find it by bisection
            blk, _ = find_change(lambda b, rh=rh: row(b) == rh, lo, hi)
        else:
            break
        if len(out["changes"]) >= MAX_ROW_CHANGES:
            out["complete"] = False
            break
        before = row(blk - 1)
        db, da = dict(before), dict(rh)
        if db.get(uid, 0) != da.get(uid, 0):  # a change that moved the weight on you: its events name the extrinsic
            evs = _row_events(arch, netuid, v, hk, blk)
            kind = "set_weights"
            if any(e["event"] != "WeightsSet" for e in evs) or (cr and evs and all(e["xt"] in (None, "None") for e in evs)) or (cr and not evs):
                kind = "reveal"
            xts = sorted({e["xt"] for e in evs if e["xt"] not in (None, "None")}) if kind == "set_weights" else []
        else:  # same weight on you: no event read (on a commit-reveal subnet every row change is a reveal)
            kind, xts = ("reveal" if cr else "set_weights"), []
        out["changes"].append({"block": blk, "kind": kind, "w_u16_before": db.get(uid, 0), "w_u16_after": da.get(uid, 0),
                               "row_sum_before": sum(db.values()), "row_sum_after": sum(da.values()),
                               "extrinsics": [f"{blk}-{x}" for x in xts]})
        hi = blk - 1
    out["changes"].reverse()
    d2 = dict(row(end))
    out["e2_w_u16"], out["e2_row_sum"] = d2.get(uid, 0), sum(d2.values())
    return out


def attribute_row(arch: Archive, netuid: int, v: int, hk: str, uid: int, E1: int, E2: int, cr: bool) -> dict:
    """The block and extrinsic that gave validator v its E2 weight row (set_weights, or a commit-reveal reveal and the
    commits it consumed), plus a ghost-commit check (an older commit revealed after a newer one), and every row change
    between E1 and E2 (row_changes), so the weight the evidence table shows at E1 is traced to E2 call by call."""
    out = {"validator": v, "hotkey": hk}
    r1, r2 = weights_row(arch, netuid, v, E1), weights_row(arch, netuid, v, E2)
    try:
        out["history"] = h = row_changes(arch, netuid, v, hk, uid, E1, E2, cr)
        mark_same_block(arch, netuid, hk, E2, h["changes"])
        mv = [c for c in h["changes"] if c["w_u16_before"] != c["w_u16_after"]]
        if mv:  # the call that moved the weight on you most (ties: the newer one)
            m = max(reversed(mv), key=lambda c: abs(c["w_u16_before"] - c["w_u16_after"]))
            out["moved_at"] = {k: m[k] for k in ("block", "kind", "w_u16_before", "w_u16_after", "extrinsics", "epoch_order") if k in m}
    except CacheMiss:
        pass
    if r1 == r2:
        out["row_change_block"] = None
        out["note"] = "weight row identical at E1 and E2 (only its last_update / activity changed)"
        return out
    blk, probes = _last_update_change(arch, netuid, v, E1, E2, lambda b: weights_row(arch, netuid, v, b) == r2)
    before = dict(weights_row(arch, netuid, v, blk - 1)); after = dict(r2)
    out.update(row_change_block=blk, storage_probes=probes + 2,
               w_on_uid_u16_before_after=[before.get(uid, 0), after.get(uid, 0)],
               row_sum_before_after=[sum(before.values()), sum(after.values())])
    evs = _row_events(arch, netuid, v, hk, blk)
    seen: dict = {}
    for e in evs:
        k = (e["phase"], e["xt"], e["event"], e["attrs"][:120])
        if k in seen: seen[k]["count"] += 1
        else: seen[k] = {"block": blk, "phase": e["phase"], "xt": e["xt"], "event": e["event"], "attrs": e["attrs"][:120], "count": 1}
    out["events"] = list(seen.values())
    kind = "set_weights"
    if any(e["event"] != "WeightsSet" for e in evs) or (cr and evs and all(e["xt"] in (None, "None") for e in evs)):
        kind = "reveal"
    out["kind"] = kind
    if kind == "reveal" and blk == E2:
        same = next((c.get("epoch_order") for c in (out.get("history") or {}).get("changes") or [] if c["block"] == blk), None)
        if same is None:
            tmp = [{"block": blk, "kind": "reveal"}]
            mark_same_block(arch, netuid, hk, E2, tmp)
            same = tmp[0].get("epoch_order")
        if same:
            out["epoch_order"] = same
    if kind == "set_weights":
        xts = sorted({e["xt"] for e in evs if e["xt"] not in (None, "None")})
        out["extrinsics"] = [f"{blk}-{x}" for x in xts]
    if cr or kind == "reveal":
        used = sorted(commits(arch, netuid, hk, blk - 1) - commits(arch, netuid, hk, blk))
        out["commits_consumed"] = [{"commit_block": cb, "reveal_round": rr, "extrinsics": commit_extrinsic(arch, netuid, hk, cb)}
                                   for _, cb, rr in used]
        # ghost commit: was there an earlier reveal in (E1, blk) from a NEWER commit than the ones revealed at blk?
        rb = weights_row(arch, netuid, v, blk - 1)
        ghost = None
        if rb != r1 and out["commits_consumed"]:
            b0, _ = _last_update_change(arch, netuid, v, E1, blk - 1, lambda b: weights_row(arch, netuid, v, b) != r1)
            used0 = sorted(commits(arch, netuid, hk, b0 - 1) - commits(arch, netuid, hk, b0))
            newest_final = max(c["commit_block"] for c in out["commits_consumed"])
            newer = [cb for _, cb, _ in used0 if cb > newest_final]
            ghost = {"earlier_reveal_block": b0, "earlier_commits": [cb for _, cb, _ in used0],
                     "is_ghost": bool(newer),
                     "text": (f"ghost commit: the newer commit of block {max(newer):,} was revealed at {b0:,} and then "
                              f"overwritten at {blk:,} by the older commit of block {newest_final:,}") if newer else
                             "checked: no newer commit was overwritten by an older one in this window"}
        out["ghost_check"] = ghost or {"is_ghost": False, "text": "checked: one reveal changed the row in this window"}
    return out


def attribute_hyper(arch: Archive, netuid: int, name: str, E1: int, E2: int) -> dict:
    try:
        v2 = arch.storage(name, [netuid], E2 - 1)
        v1 = arch.storage(name, [netuid], E1 - 1)
    except Exception as ex:  # noqa: BLE001
        return {"name": name, "error": str(ex)[:160]}
    if v1 == v2:
        return {"name": name, "note": "same value at E1-1 and E2-1 on the SDK read"}
    blk, probes = find_change(lambda b: arch.storage(name, [netuid], b) == v2, E1 - 1, E2 - 1)
    evs = [e for e in arch.events(blk) if e["module"] in ("SubtensorModule", "AdminUtils", "Sudo")
           and e["event"] not in ("WeightsSet", "TimelockedWeightsRevealed", "StakeAdded", "StakeRemoved")]
    return {"name": name, "E1": v1, "E2": v2, "change_block": blk, "storage_probes": probes,
            "events": [{"block": blk, "xt": e["xt"], "module": e["module"], "event": e["event"], "attrs": e["attrs"][:120]}
                       for e in evs][:6]}


def attribute_runtime(arch: Archive, E1: int, E2: int) -> dict:
    s1, s2 = arch.spec(E1 - 1), arch.spec(E2 - 1)
    for t in N.spec_tags().get("ranges", []):
        if t["spec"] == s2 and E1 - 1 < t["first_block"] <= E2 - 1:
            return {"spec_E1": s1, "spec_E2": s2, "upgrade_block": t["first_block"]}
    blk, _ = find_change(lambda b: arch.spec(b) == s2, E1 - 1, E2 - 1)
    return {"spec_E1": s1, "spec_E2": s2, "upgrade_block": blk}


def _major(f: dict) -> bool:
    """A drop by the pay index's rule (scripts/index/merge.py): more than MAJOR_REL of the value, from at least MAJOR_MIN_U16."""
    return f["u16_from"] >= MAJOR_MIN_U16 and f["u16_to"] < (1 - MAJOR_REL) * f["u16_from"]


def largest_fall(pts: list) -> dict | None:
    """The largest fall between consecutive points (ties: the newer one), drop or not; None when nothing fell."""
    best = None
    for a, b in zip(pts, pts[1:]):
        d = a[1] - b[1]
        if d > 0 and (best is None or d >= best["fall"]):
            best = {"from_block": a[0], "to_block": b[0], "u16_from": a[1], "u16_to": b[1], "fall": d}
    return best


def no_drop_tail(pts: list) -> str:
    """What the window held when it held no drop: its largest fall and the epoch to pin to replay it anyway."""
    f = largest_fall(pts)
    if not f:
        return "it never fell"
    return (f"its largest fall was {_fmt(f['u16_from'])} -> {_fmt(f['u16_to'])} u16 at block {f['to_block']:,} "
            f"({_pct(f['fall'] / f['u16_from'])}; pin that epoch with ?e= or --epoch to replay it anyway)")


def search_text(span: str, falls: list, min_rel: float | None, E2: int | None, u16_from=None, u16_to=None,
                pts: list | None = None) -> str:
    """The drop search's one line (CLI check "d", hosted page's "How the epoch was found"). min_rel is unused: there is
    one drop rule (DROP_RULE)."""
    if not falls:
        tail = f"; {no_drop_tail(pts)}" if pts else ""
        return (f"Searched {span}; no drop ({DROP_RULE}){tail}. {_fmt(u16_from or 0)} u16 at the start, "
                f"{_fmt(u16_to or 0)} at the end.")
    f, k = falls[0], len(falls) - 1
    more = f"; {k} older drop{'s' if k != 1 else ''} in the window" if k else ""
    return (f"Searched {span}; the drop is at epoch {E2:,}: {_fmt(f['u16_from'])} -> {_fmt(f['u16_to'])} u16, the newest "
            f"drop ({DROP_RULE}){more}.")


def _falls(pts: list, min_rel: float | None = None) -> list[dict]:
    """The drops between consecutive points [[block, u16, ...]] by the one rule (_major: DROP_RULE), newest first, so
    the answer is about the UID's latest drop, the one the hosted page and /drops show. min_rel is unused."""
    out = []
    for a, b in zip(pts, pts[1:]):
        f = {"from_block": a[0], "to_block": b[0], "u16_from": a[1], "u16_to": b[1], "fall": a[1] - b[1]}
        if f["fall"] > 0 and _major(f):
            f["major"] = True
            out.append(f)
    return sorted(out, key=lambda f: -f["to_block"])


def role_rule(permit: bool, stake_share: float | None, dividends: int, incentive: int) -> str:
    """Which question a UID gets. A validator is paid in dividends: a UID is asked about as one when it earns more
    dividends than incentive, or holds a validator permit and either earns no incentive or holds material stake
    (MATERIAL_STAKE of the stored stake weight; such a UID's incentive usually comes from its own self-weight)."""
    if dividends > incentive:
        return "validator"
    if permit and (incentive == 0 or (stake_share or 0.0) >= MATERIAL_STAKE):
        return "validator"
    return "miner"


PIN_WORDS = {"link": "pinned by the link (?e=)", "--epoch": "pinned by --epoch"}


def pin_fell(a: int, b: int) -> bool:
    """A pinned epoch is replayed when its value fell at all (MIN_U16_DROP or more): the epoch was asked for by name."""
    return a - b > 0 and a - b >= MIN_U16_DROP


def pin_text(E1: int | None, E2: int, a: int, b: int, what: str = "incentive", source: str = "--epoch",
             min_rel: float | None = None) -> str:
    """The drop-search line when the epoch was given (a page link's ?e=, the CLI's --epoch): no search ran, so it says
    which epoch was pinned and what the stored value did there, never a 1-2 epoch "search"; whether that is a drop is
    said by the one rule (DROP_RULE). min_rel is unused."""
    d = a - b
    prev = f"epoch {E1:,}" if E1 else "the epoch before"
    if pin_fell(a, b) and _major({"u16_from": a, "u16_to": b}):
        tail = f", a fall of {_pct(d / a)}: a drop ({DROP_RULE})"
    elif pin_fell(a, b):
        tail = f", a fall of {_pct(d / a)}: smaller than a drop ({DROP_RULE}), replayed because the epoch is pinned"
    else:
        tail = "; it did not fall"
    other = "without ?e= the page" if source == "link" else "without --epoch, yuma why"
    return (f"Epoch {E2:,} {PIN_WORDS.get(source, 'pinned by ' + source)}: stored {what} {_fmt(a)} -> {_fmt(b)} u16 from {prev} "
            f"to {E2:,}{tail}. No search was run; {other} searches the last ~7 days for the newest drop.")


def table_rows(singles: list, ms: dict | None, k: int = 5) -> list[dict]:
    """The inputs the evidence table shows (why.js evidence): in the smallest set, or bringing back at least 1% alone;
    at most k; the best single one when none qualifies."""
    inset = {tuple(s["input"]) for s in (ms or {}).get("steps") or []}
    rows = [s for s in singles if tuple(s["input"]) in inset or abs(s.get("restored") or 0) >= 0.01][:k]
    return rows or singles[:1]


def _input_name(inp, uid, val: bool) -> str:
    k, v = inp[0], inp[1]
    if k == "row":
        return "your own weights" if val and v == uid else f"UID {v}"
    if k == "stake":
        return "your own stake" if val and v == uid else f"UID {v}'s stake"
    if k == "bonds":
        return "your own bond row" if v == uid else f"UID {v}'s bonds"
    return str(v) if k == "hyper" else "the runtime"


def _and(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def together_text(res: dict) -> str | None:
    """Plain words for why the smallest set that brings the pay back needs several inputs, from the replay's own numbers.
    When the set is validators who stopped weighting a miner and the numbers show a kappa crossing (the stake still
    weighting it is under kappa, so consensus is 0 and its weight is clipped; the set's stake lifts it over kappa and no
    smaller part of the set does), it says so; otherwise it gives each input's share alone against the share together."""
    ms = res.get("minimal_set") or {}
    steps = ms.get("steps") or []
    if not ms.get("reached") or len(steps) < 2:
        return None
    uid, val = res.get("uid"), res.get("role") == "validator"
    E2 = (res.get("epochs") or {}).get("E2")
    singles = {tuple(s["input"]): s for s in res.get("singles") or []}
    rows = [singles.get(tuple(st["input"])) for st in steps]
    if any(s is None for s in rows):
        return None
    names = [_input_name(st["input"], uid, val) for st in steps]
    k = len(steps)
    alts = [a for a in ms.get("last_step_alternatives") or [] if a.get("restored", 0) >= TARGET]
    swap = set_members(res)
    ww = res.get("who_weights") or {}
    kappa, base = ww.get("kappa"), ww.get("stake_weighting_uid")
    if (not val and kappa and base is not None and ww.get("consensus_uid") == 0 and E2
            and all(st["input"][0] == "row" for st in steps)
            and all((s.get("w_uid_E1") or 0) > 0 and (s.get("w_uid_E2") or 0) == 0 for s in rows)):
        shares = [s.get("stake_share_E2") or s.get("stake_share_E1") or 0.0 for s in rows]
        tot = sum(shares)
        if base < kappa <= base + tot and base + tot - min(shares) < kappa:
            src = (ww.get("src") or {}).get("clipped")
            e1 = stake_weighting_E1(res)
            E1 = (res.get("epochs") or {}).get("E1")
            fell = (f"{_pct(e1)} of active stake weighted UID {uid} at epoch {E1:,} and {_pct(base)} at {E2:,}" if e1 is not None and E1
                    else f"at epoch {E2:,} the validators still weighting UID {uid} held {_pct(base)} of active stake")
            undo = (f"undoing {swap}" if alts else f"undoing {_and(names)} together")
            alone = ("no one of them alone does" if all((singles.get(tuple(x["input"])) or {}).get("restored", 0) < TARGET
                                                        for x in steps + alts) else "")
            return (f"Why it takes {k}: {fell}; kappa is {_pct(kappa)}, so its consensus was 0 and every weight on it was "
                    f"clipped" + (f" ({src})" if src else "") + f". The stake weighting it fell below kappa: {undo} lifts it "
                    f"back over ({_and(names)}: {_pct(base + tot)})" + (f"; {alone}" if alone else "") + ".")
    alone = [s.get("restored") or 0.0 for s in rows]
    cur = ms.get("restored") or 0.0
    if max(alone) < NOTHING:
        # plain words, never "at most 0%" or "add up to (0.0%)"
        txt = (f"Why it takes {k}: no single change brings any of it back; together they bring back {_pct(cur)}: they act "
               f"together, not one by one")
    else:
        txt = (f"Why it takes {k}: no input brings back {_pct(TARGET)} alone ("
               + "; ".join(f"{n} alone {_alone(a)}" for n, a in zip(names, alone)) + f"); together they bring back {_pct(cur)}")
        if cur > sum(alone) + 0.01:
            txt += f", more than the {_pct(sum(alone))} their shares add up to alone: they act together, not one by one"
    if alts:
        txt += f". The set is not unique: {swap} brings it back too"
    return txt + "."


def _change_block(res: dict, v: int) -> int | None:
    a = next((x for x in res.get("attribution") or [] if x.get("validator") == v), {})
    return (a.get("moved_at") or {}).get("block") or a.get("row_change_block")


def what_to_do(res: dict) -> str | None:
    """One plain "What you can do" line for the verdict's class, from the verdict's own facts."""
    v = res.get("verdict") or {}
    c, uid = v.get("class"), res.get("uid")
    s0 = (res.get("singles") or [None])[0] or {}
    inp = s0.get("input") or [None, None]
    E2 = (res.get("epochs") or {}).get("E2")
    at = lambda b: f" at block {b:,}" if b else (f" around epoch {E2:,}" if E2 else "")
    if c in ("validator_weights", "ghost_commit") and inp[0] == "row":
        b = _change_block(res, inp[1])
        return (f"Ask validator UID {inp[1]}'s owner why its weights on you changed{at(b)}, or check whether your miner's "
                f"answers changed then.")
    if c == "activity_cutoff" and inp[0] == "row":
        return (f"Validator UID {inp[1]} stopped setting weights; nothing on your side caused that. Ask its owner, or wait "
                f"until it sets weights again.")
    if c in ("validator_weights_set", "mixed"):
        return ("Several validators lowered your weight at once, which usually means their scoring of your miner changed: "
                f"check your miner's answers and logs{at(None)}.")
    if c == "nobody_weights_you":
        return axon_words(res.get("axon")) or ("Validators are not scoring you: check that your axon is served on chain (IP "
                                                "and port) and answering requests.")
    if c == "consensus_clipped":
        return ("Too little validator stake weights you to clear kappa: make sure every validator can reach your axon, so "
                "more of them score you.")
    if c == "weights_masked":
        return ("Wait: weights set before you registered, or by validators past the activity cutoff, do not count; they do "
                "once those validators set weights again.")
    if c == "commit_reveal_mask":
        return ("Nothing to fix on your side: these validators' weights on you count once their older commits are revealed.")
    if c == "self_weight":
        return f"Nothing to fix: this was UID {uid}'s own self-weight. Its validator pay is its dividends; ask about those."
    if c == "validator_stake" and inp[0] == "stake":
        return f"Validator UID {inp[1]}'s stake changed; nothing on your side caused that."
    if c == "hyperparameter":
        return f"The subnet owner changed {inp[1]}: ask them, or read the subnet's announcements."
    if c == "runtime":
        return "A chain runtime upgrade changed the epoch code; nothing on your side caused it."
    if c in ("unexplained", "validator_dividends_unexplained"):
        return "No tested input explains it: compare the two epochs in the trace, or file the issue with this page's link."
    if c == "no_drop":
        return "Nothing to fix: no drop here. To replay a smaller fall, pin its epoch with ?e= (or --epoch)."
    if c == "validator_steady":
        return "Nothing to fix: your dividends held."
    if c == "validator_no_dividends":
        t = v.get("text") or ""
        if "inactive" in t:
            return "Set weights again: a validator past the activity cutoff earns no dividends."
        if "no validator permit" in t:
            return "Hold more stake: permits go to the largest stakes, and only permitted validators earn dividends."
        return "Keep setting weights: dividends come from bonds, which build up over epochs."
    if c == "validator_dividends_weights" and inp[0] == "row":
        if inp[1] == uid:
            b = _change_block(res, uid)
            return f"Your own weight change{at(b)} moved your dividends: compare the weights you sent before and after it."
        return (f"Validator UID {inp[1]}'s weight change moved your dividends; nothing on your side caused it unless your "
                f"weights drifted from consensus.")
    if c == "validator_dividends_bonds":
        return "Your bonds changed: keep weighting the same miners steadily; bonds follow your weights over epochs."
    if c == "validator_dividends_stake":
        return "A stake change moved your dividends; check your own stake and the other validators' stake at those epochs."
    if c == "validator_dividends_set":
        return "Several inputs moved your dividends together; the table shows which, and how much each brings back."
    if c == "ghost_commit_validator":
        return "Wait for each weight commit to be revealed before you commit again, so two commits are never in flight."
    if c == "deregistered":
        return "Register again: a new UID starts from zero, in its immunity period."
    if c == "just_registered":
        return "Wait for the subnet's next epoch."
    if c == "not_registered":
        return "Check the hotkey and the subnet number."
    return None


def stake_weighting_E1(res: dict) -> float | None:
    """The share of active stake that weighted the UID at epoch E1: the replay's own E1 number when the run kept it
    (who_weights_E1), else the E2 share plus the E1 stake of every changed validator row that weighted it at E1 and
    not at E2 (validators whose row did not change weighted it at both epochs)."""
    w1 = (res.get("who_weights_E1") or {}).get("stake_weighting_uid")
    if w1 is not None:
        return w1
    base = (res.get("who_weights") or {}).get("stake_weighting_uid")
    if base is None:
        return None
    gone = [s for s in res.get("singles") or [] if s["input"][0] == "row" and (s.get("w_uid_E1") or 0) > 0
            and not (s.get("w_uid_E2") or 0) and s["input"][1] != res.get("uid")]
    return base + sum(s.get("stake_share_E1") or s.get("stake_share_E2") or 0.0 for s in gone)


def set_members(res: dict) -> str | None:
    """The smallest set in words, with the members that can stand in for its last one: "UID 251 plus any one of
    UID 42, 199, 2 or 230" (each of those completes the set), else "UID 251 and UID 42". None without a set."""
    ms = res.get("minimal_set") or {}
    steps = ms.get("steps") or []
    if len(steps) < 2:
        return None
    uid, val = res.get("uid"), res.get("role") == "validator"
    names = [_input_name(st["input"], uid, val) for st in steps]
    alts = [a for a in ms.get("last_step_alternatives") or [] if a.get("restored", 0) >= TARGET]
    if not alts:
        return _and(names)
    last = [steps[-1]["input"]] + [a["input"] for a in alts]
    ids = [str(i[1]) for i in last]
    if all(i[0] == "row" for i in last):
        pick = "UID " + ", ".join(ids[:-1]) + " or " + ids[-1]
    else:
        pick = _and([_input_name(i, uid, val) for i in last]).replace(" and ", " or ")
    head = _and(names[:-1])
    return f"{head} plus any one of {pick}"


# ================================================================================================ main analysis
class Why:
    def __init__(self, netuid: int, who: str, frm: int | None = None, to: int | None = None, engine: str = "auto",
                 arch: Archive | None = None, on_first=None, first_only: bool = False, role: str | None = None,
                 pin: int | None = None, pin_source: str = "--epoch"):
        # pin: explain this epoch (and the one before it) without searching: the CLI's --epoch, the page's ?e=
        self.pin, self.pin_source = pin, pin_source
        if pin is not None:
            frm, to = pin - 1, pin
        self.netuid, self.who, self.frm, self.to, self.want = netuid, str(who), frm, to, engine
        self.role_req = role               # "miner" / "validator" forces the side; None: decided from the chain
        self.arch = arch or Archive()
        self.on_first = on_first          # called with the phase-1 answer (first read) before the replay starts
        self.first_only = first_only      # stop after phase 1
        self.t = {}
        self.res: dict = {"schema": SCHEMA, "netuid": netuid, "query": {"who": str(who), "from": None if pin else frm,
                                                                         "to": None if pin else to, "epoch": pin, "engine": engine},
                          "checks": [], "verdict": None}

    def _tick(self, name, t0):
        self.t[name] = round(time.time() - t0, 2)

    def check(self, code, status, text, **kw):
        self.res["checks"].append({"code": code, "status": status, "text": text, **kw})

    def verdict(self, cls, text, **kw):
        self.res["verdict"] = {"class": cls, "text": text, **kw}

    # ------------------------------------------------------------------ (a) + (b)
    def identity(self):
        A, n = self.arch, self.netuid
        to = self.to or A.head()
        frm = self.frm if self.frm is not None else to - DEFAULT_WINDOW
        self.res["query"].update({"from_resolved": frm, "to_resolved": to})
        if self.who.isdigit():
            uid = int(self.who)
            hk_to = A.storage("Keys", [n, uid], to)
            reg0 = int(A.storage("BlockAtRegistration", [n, uid], to) or 0) if hk_to else 0
            hk_from = A.storage("Keys", [n, uid], frm)
            if not hk_to:
                self.check("a", "fail", f"UID {uid} does not exist on SN{n} at block {to:,}.")
                self.verdict("not_registered", f"UID {uid} does not exist on SN{n} at block {to:,}.")
                return None
            if hk_from != hk_to:
                blk, _ = find_change(lambda b: A.storage("Keys", [n, uid], b) == hk_to, frm, to)
                self.check("a", "info", f"UID {uid} changed hands at block {blk:,}: {_short(str(hk_from))} -> {_short(hk_to)}. "
                           f"Only blocks from {blk:,} on are this hotkey's pay.", changed_at=blk, previous_hotkey=hk_from)
                frm = blk
            else:
                # a registration hands the UID to one hotkey, so it has held it since: say so instead of the
                # (possibly one-block) search window
                self.check("a", "pass", f"UID {uid} has had hotkey {_short(hk_to)} since it registered at block {reg0:,} "
                           f"({to - reg0:,} blocks before {to:,}).", held_since=reg0)
            hk = hk_to
        else:
            hk = self.who
            uid_to = A.storage("Uids", [n, hk], to)
            uid_from = A.storage("Uids", [n, hk], frm)
            if uid_to is None:
                if uid_from is None:
                    self.check("a", "fail", f"Hotkey {_short(hk)} is not registered on SN{n} at block {frm:,} or {to:,}.")
                    self.verdict("not_registered", f"Hotkey {hk} is not registered on SN{n} (checked blocks {frm:,} and {to:,}).")
                    return None
                blk, _ = find_change(lambda b: A.storage("Uids", [n, hk], b) is None, frm, to)
                now = A.storage("Keys", [n, int(uid_from)], to)
                self.check("a", "fail", f"Hotkey {_short(hk)} was deregistered from UID {uid_from} at block {blk:,}; "
                           f"UID {uid_from} now belongs to {_short(str(now))}.", deregistered_at=blk)
                self.verdict("deregistered", f"You were deregistered: hotkey {_short(hk)} lost UID {uid_from} on SN{n} at block "
                             f"{blk:,} (UID {uid_from} now belongs to {_short(str(now))}). Deregistered UIDs earn nothing.",
                             deregistered_at=blk, uid=int(uid_from))
                return None
            uid = int(uid_to)
            if uid_from is not None and int(uid_from) != uid:
                blk, _ = find_change(lambda b: A.storage("Uids", [n, hk], b) == uid, frm, to)
                self.check("a", "info", f"Hotkey moved from UID {uid_from} to UID {uid} at block {blk:,} (re-registered).", moved_at=blk)
                frm = blk
            elif uid_from is None:
                blk, _ = find_change(lambda b: A.storage("Uids", [n, hk], b) is not None, frm, to)
                self.check("a", "info", f"Hotkey registered as UID {uid} at block {blk:,} (inside the window).", registered_in_window=blk)
                frm = blk
            else:
                reg0 = int(A.storage("BlockAtRegistration", [n, uid], to) or 0)
                self.check("a", "pass", f"Hotkey {_short(hk)} has held UID {uid} since it registered at block {reg0:,} "
                           f"({to - reg0:,} blocks before {to:,}).", held_since=reg0)
        reg = int(A.storage("BlockAtRegistration", [n, uid], to) or 0)
        imm = int(A.storage("ImmunityPeriod", [n], to) or 0)
        E_to = A.last_epoch(n, to)
        tempo = int(A.storage("Tempo", [n], to) or 0)
        self.res.update(uid=uid, hotkey=hk, registered_at=reg)
        if reg > frm:
            frm = reg
        age = to - reg
        if E_to < reg:
            self.check("b", "fail", f"Registered at block {reg:,}; no epoch has run since (last epoch {E_to:,}, tempo {tempo}).")
            self.verdict("just_registered", f"UID {uid} registered at block {reg:,} and no epoch of SN{n} has run since, so it "
                         f"has not been paid yet (next epoch within {tempo + 1} blocks of the last one, {E_to:,}).")
            return None
        if age < imm:
            self.check("b", "info", f"In immunity period: registered at block {reg:,}, {age:,} blocks before {to:,} "
                       f"(immunity {imm:,} blocks). Immunity protects from pruning; it does not pay.", in_immunity=True)
        else:
            self.check("b", "pass", f"Registered at block {reg:,} ({age:,} blocks before {to:,}; immunity {imm:,}).", in_immunity=False)
        self.res["query"]["from_effective"] = frm
        return uid, hk, frm, to, E_to

    # ------------------------------------------------------------------ engine choice
    def engine_for(self, E: int):
        spec = self.arch.spec(E - 1)
        tag = N.tag_for_spec(spec)
        has = N.runner_path(tag).exists()
        if not has and self.want != "python":
            try:  # pip install: fetch the prebuilt runner for this runtime from the GitHub release (sha256-pinned)
                N.ensure_runner(tag)
                has = True
            except N.RunnerUnavailable as ex:
                self.fallback_reason = str(ex)
        use_native = self.want == "native" or (self.want == "auto" and has)
        if self.want == "native" and not has:
            raise SystemExit(f"no native runner for spec {spec} ({tag}): {getattr(self, 'fallback_reason', N.runner_path(tag))}")
        return ("native" if use_native else "python"), spec, tag, has

    # ------------------------------------------------------------------ (c)
    def who_weights(self, view: dict, uid: int, E: int, src_prefix: str = ""):
        vals = sorted(view["validators"], key=lambda v: -v["stake_share"])
        active = [v for v in vals if v["stake_share"] > 0]
        weighting = [v for v in active if v["w_on_uid"] > 0]
        raw_only = [v for v in active if v["w_raw_on_uid"] > 0 and v["w_on_uid"] == 0]
        share_w = sum(v["stake_share"] for v in weighting)
        top = active[:6]
        facts = {"epoch": E, "active_validators": len(active), "stake_weighting_uid": share_w,
                 "validators_weighting_uid": [v["uid"] for v in weighting],
                 "masked": [{"uid": v["uid"], "outdated": v["outdated_on_uid"], "active": v["active"]} for v in raw_only],
                 "consensus_uid": view["consensus_uid"], "kappa": view["kappa"],
                 "top_validators": [{k: v[k] for k in ("uid", "hotkey", "stake_share", "n_weighted", "w_raw_on_uid", "w_on_uid", "last_update", "active")} for v in top],
                 "src": view.get("src", {})}
        src = view.get("src", {})
        cite = lambda k: f" ({src[k]})" if src.get(k) else ""
        crm = [v for v in active if v.get("cr_masked_on_uid")]
        share_crm = sum(v["stake_share"] for v in crm)
        facts["cr_masked"] = [{"uid": v["uid"], "stake_share": v["stake_share"], "pending_commit_block": v.get("pending_commit_block"),
                               "w_raw_on_uid": v["w_raw_on_uid"]} for v in crm]
        if crm and share_crm >= share_w:
            reg = view.get("uid_registered_at")
            per = "; ".join(f"UID {v['uid']} ({_pct(v['stake_share'])} of active stake, {_pct(v['w_raw_on_uid'])} of its row on you"
                            + (f", commit pending since block {v['pending_commit_block']:,}" if v.get("pending_commit_block") else "") + ")"
                            for v in crm[:4])
            rest = (f" Only {_pct(share_w)} of active stake still reaches you." if weighting else " No other validator's weight reaches you.")
            txt = (f"Commit-reveal column mask: {len(crm)} validator(s) holding {_pct(share_crm)} of active stake weight UID {uid}, "
                   f"but each still had a weight commit pending from before you registered" + (f" (block {reg:,})" if reg else "") +
                   f", and the epoch drops a validator's weights to every UID registered after its earliest pending commit"
                   f"{cite('cr_mask')}: {per}.{rest} Their weights count once those older commits are revealed.")
            self.check("c", "fail", txt, **facts)
            return "commit_reveal_mask", txt, facts
        if not weighting:
            if raw_only:
                why = "; ".join(f"UID {v['uid']} ({_pct(v['stake_share'])} of active stake) " +
                                ("set its weights before you registered, so the epoch drops them as outdated"
                                 if v["outdated_on_uid"] else "is not active / has no permit") for v in raw_only[:4])
                txt = (f"No active validator's weight reaches UID {uid} at epoch {E:,}: their weights on you are masked{cite('weights_outdate_mask')}. {why}.")
                cls = "weights_masked"
            else:
                tops = ", ".join(f"UID {v['uid']} ({_pct(v['stake_share'])}, weights {v['n_weighted']} UIDs)" for v in top[:4])
                txt = (f"Nobody weights you: no active permitted validator has a nonzero weight on UID {uid} at epoch {E:,}. "
                       f"Top validators by stake: {tops}.")
                cls = "nobody_weights_you"
            self.check("c", "fail", txt, **facts)
            return cls, txt, facts
        if share_w < view["kappa"] - 1e-9 and view["consensus_uid"] == 0:
            txt = (f"Weighted by {len(weighting)} validator(s) holding {_pct(share_w)} of active stake, below kappa "
                   f"({_pct(view['kappa'])}): consensus for UID {uid} is 0{cite('consensus')} and every weight on it is clipped to 0{cite('clipped')}.")
            self.check("c", "fail", txt, **facts)
            return "consensus_clipped", txt, facts
        # count only weight that matters: a validator giving the UID a sliver of its row (about 3/65,535 or less) does
        # not make it "weighted"; and say how much survives consensus clipping
        tiny = [v for v in weighting if v["w_on_uid"] < TINY_W]
        share_tiny = sum(v["stake_share"] for v in tiny)
        kept = sum(v["stake_share"] * v.get("clipped_on_uid", 0.0) for v in weighting)
        facts.update(stake_weighting_tiny=share_tiny, validators_tiny=[v["uid"] for v in tiny], weight_after_clipping=kept)
        if share_w > 0 and share_tiny / share_w >= 0.5:
            txt = (f"{len(weighting)} active validator(s) holding {_pct(share_w)} of active stake have UID {uid} in their weights at epoch "
                   f"{E:,}, but {_pct(share_tiny / share_w)} of that stake gives it less than {TINY_W * 100:.3f}% of its row "
                   f"(about 3/65,535 in u16 or less); after consensus clipping{cite('clipped')} the stake-weighted weight on it is {kept:.6f} "
                   f"(normalised, 1 = all weight).")
            self.check("c", "info", txt, **facts)
            return None, None, facts
        self.check("c", "pass", f"{len(weighting)} active validator(s) holding {_pct(share_w)} of active stake weight UID {uid} at epoch {E:,}; "
                   f"after consensus clipping the stake-weighted weight on it is {kept:.6f} (normalised, 1 = all weight).", **facts)
        return None, None, facts

    def last_weight_samples(self, vs: list[int], uid: int, lo: int, hi: int, k: int = 6) -> dict:
        """For each validator, its Weights row on uid at k blocks spread over [lo, hi] (storage reads, cached)."""
        blocks = sorted({int(lo + (hi - lo) * i / max(1, k - 1)) for i in range(k)})
        out = {}
        for v in vs:
            ws = [[b, int(dict(weights_row(self.arch, self.netuid, v, b)).get(uid, 0))] for b in blocks]
            seen = [b for b, w in ws if w > 0]
            out[str(v)] = {"sampled_blocks": blocks, "weights_u16": ws, "weighted_you_at": seen,
                           "last_seen": max(seen) if seen else None,
                           "last_weight_u16": next((w for b, w in reversed(ws) if w > 0), None)}
        return out

    # ------------------------------------------------------------------ validator side: ghost commit
    def validator_ghost(self, uid, hk, E) -> bool:
        """For a validator on a commit-reveal subnet (it has a weight row at E): did its own older commit overwrite its
        newest weights just before the epoch? Sets the verdict and returns True when it did."""
        A, n = self.arch, self.netuid
        try:
            if not A.storage("CommitRevealWeightsEnabled", [n], E) or not weights_row(A, n, uid, E):
                return False
            t0 = time.time()
            g = ghost_for_validator(A, n, uid, hk, E)
            self._tick("ghost_s", t0)
        except CacheMiss:
            return False
        if not g:
            return False
        self.res["validator_ghost"] = g
        if not g["is_ghost"]:
            self.check("g", "pass", f"Validator UID {uid}: {g['text']}.")
            return False
        self.check("g", "fail", f"Validator UID {uid}: {g['text']}.", **{k: g["ghosts"][-1][k] for k in ("revealed_newest_at", "overwritten_at")})
        self.res["epochs"] = {"E1": None, "E2": E}
        self.verdict("ghost_commit_validator", f"Ghost commit: {g['text'][0].upper() + g['text'][1:]}. Both commits were in "
                     f"flight together and the newer one carried the earlier drand round, so subtensor revealed it as soon as "
                     f"that round's pulse was on chain and the older one when its later round arrived.", newest_row_live_blocks=g["newest_row_live_blocks"])
        return True

    # ------------------------------------------------------------------ phase 1: first read
    def stored_rows(self, E: int, uid: int) -> list[dict]:
        """Validators at epoch E as storage shows them, no replay: the StakeWeight the epoch stored, the permit, and each
        Weights row (normalised to sum 1) with its share on `uid`. What a weight-history page reads."""
        A, n = self.arch, self.netuid
        sw = A.vec("StakeWeight", [n], E)
        perm = A.vec("ValidatorPermit", [n], E)
        ok = [v for v in range(len(sw)) if sw[v] and (not perm or (v < len(perm) and perm[v]))]
        tot = float(sum(sw[v] for v in ok))
        if not tot:
            return []
        rows = {int(k): {int(a): int(w) for a, w in (r or [])} for k, r in A.storage_map("Weights", [n], E)}
        out = []
        for v in ok:
            r = rows.get(v, {})
            s = sum(r.values())
            out.append({"uid": v, "stake_share": sw[v] / tot, "n_weighted": len(r), "w_raw_u16": r.get(uid, 0),
                        "w_on_uid": (r.get(uid, 0) / s) if s else 0.0})
        return sorted(out, key=lambda x: -x["stake_share"])

    def first_read(self, uid: int, hk: str, E_to: int, pair, bis: dict, t_all: float) -> dict:
        """Phase 1: what storage says before any replay. Registration and immunity (checks a, b), who has the UID in its
        stored Weights row at the latest epoch, the epoch where the stored Incentive fell, and the weight-history
        candidate (the validator with the largest stake x drop in normalised weight on the UID, as scripts/baseline
        scores it). Labelled as a first read: the replay (phase 2) replaces it."""
        A, n = self.arch, self.netuid
        f = {"phase": 1, "label": "first read, proof running", "netuid": n, "uid": uid, "hotkey": hk, "latest_epoch": E_to,
             "checks": [dict(c) for c in self.res["checks"] if c["code"] in ("a", "b")], "lines": []}
        L = f["lines"]
        try:
            vs = self.stored_rows(E_to, uid)
            w = [v for v in vs if v["w_on_uid"] > 0]
            share = sum(v["stake_share"] for v in w)
            f["who_weights"] = {"epoch": E_to, "validators": len(vs), "weighting": [v["uid"] for v in w], "stake_share_weighting": share,
                                "top": vs[:6]}
            if not vs:
                L.append(f"Epoch {E_to:,}: the chain stored no stake weight for SN{n}'s validators.")
            elif not w:
                top = ", ".join(f"UID {v['uid']} ({_pct(v['stake_share'])}, {v['n_weighted']} UIDs weighted)" for v in vs[:4])
                L.append(f"Nobody weights you in storage: none of the {len(vs)} validators with stake has UID {uid} in its Weights "
                         f"row at epoch {E_to:,}. Top by stake weight: {top}.")
            else:
                small = lambda x: "<0.1%" if 0 < x < 0.0005 else _pct(x)
                top = "; ".join(f"UID {v['uid']} ({_pct(v['stake_share'])} of stake weight, {small(v['w_on_uid'])} of its row)" for v in w[:4])
                L.append(f"{len(w)} of {len(vs)} validators, holding {_pct(share)} of stake weight, have UID {uid} in their stored "
                         f"Weights row at epoch {E_to:,}: {top}.")
                f["stake_note"] = STAKE_NOTE
            if pair:
                E1, E2 = pair
                i1, i2 = A.incentive(n, E1), A.incentive(n, E2)
                a, b = (i1[uid] if uid < len(i1) else 0), (i2[uid] if uid < len(i2) else 0)
                f["drop"] = {"E1": E1, "E2": E2, "u16_E1": a, "u16_E2": b}
                L.append(f"Pay fell at epoch {E2:,}: stored Incentive {_fmt(a)} -> {_fmt(b)} u16 (epoch before: {E1:,}).")
                r1 = {v["uid"]: v for v in self.stored_rows(E1, uid)}
                r2 = vs if E2 == E_to else self.stored_rows(E2, uid)
                cands = []
                for v in r2:
                    w1 = r1.get(v["uid"], {}).get("w_on_uid", 0.0)
                    s = v["stake_share"] * (w1 - v["w_on_uid"])
                    if s > 0:
                        cands.append({"uid": v["uid"], "score": s, "stake_share_E2": v["stake_share"], "w_E1": w1, "w_E2": v["w_on_uid"]})
                cands.sort(key=lambda c: -c["score"])
                f["candidate"] = cands[0] if cands else None
                f["candidates"] = cands[:5]
                if cands:
                    c = cands[0]
                    L.append(f"Weight-history candidate: validator UID {c['uid']} ({_pct(c['stake_share_E2'])} of stake weight) had "
                             f"{_pct(c['w_E1'])} of its row on you at epoch {E1:,} and {_pct(c['w_E2'])} at {E2:,}, the largest "
                             f"stake x weight drop" + (f" (next: UID {cands[1]['uid']})" if len(cands) > 1 else "") + ".")
                else:
                    L.append(f"No validator's stored weight on you fell between epochs {E1:,} and {E2:,}: the cause is elsewhere "
                             f"(stake, masking, clipping, a hyperparameter or the runtime); the replay tests each.")
            elif bis.get("text"):
                L.append(bis["text"])
        except CacheMiss as ex:
            f["unavailable"] = str(ex)
            L.append("First read incomplete offline (a storage read is not in the cache).")
        f["note"] = ("Read from storage only: masking (outdated weights, commit-reveal), consensus clipping and the size of each "
                     "cause are not checked yet. The replay in subtensor's epoch code replaces this.")
        f["elapsed_s"] = round(time.time() - t_all, 2)
        return f

    # ------------------------------------------------------------------ validators: dividends
    def detect_role(self, uid, frm, to) -> str:
        """A UID is asked about as a validator when it earns (or earned at the window start) more dividends than
        incentive, or holds a validator permit and earns no incentive. A validator is paid in dividends: the miner
        questions (who weights you, consensus on you) do not apply to it."""
        if self.role_req in ("miner", "validator"):
            return self.role_req
        A, n = self.arch, self.netuid
        try:
            perm = A.vec("ValidatorPermit", [n], to)
            d_to, d_fr = A.vec("Dividends", [n], to), A.vec("Dividends", [n], frm)
            i_to, i_fr = A.incentive(n, to), A.incentive(n, frm)
        except CacheMiss:  # offline without these reads cached: the miner question, as before
            return "miner"
        g = lambda v: (v[uid] or 0) if v and uid < len(v) else 0
        try:
            sw = A.vec("StakeWeight", [n], to)
            share = g(sw) / float(sum(sw)) if sw and sum(sw) else 0.0
        except CacheMiss:  # offline without the read cached: the rule without the stake test
            share = None
        d, i = max(g(d_to), g(d_fr)), max(g(i_to), g(i_fr))
        self.res["role_facts"] = {"block": to, "permit": bool(g(perm)), "stake_weight_share": share, "dividends_u16": d,
                                  "incentive_u16": i, "material_stake": MATERIAL_STAKE}
        return role_rule(bool(g(perm)), share, d, i)

    def validator_first_read(self, uid, hk, E_to, pair, t_all) -> dict:
        """Phase 1 for a validator: its stored Dividends, ValidatorTrust, permit and stake weight, no replay."""
        A, n = self.arch, self.netuid
        f = {"phase": 1, "role": "validator", "label": "first read, proof running", "netuid": n, "uid": uid, "hotkey": hk,
             "latest_epoch": E_to, "checks": [dict(c) for c in self.res["checks"] if c["code"] in ("a", "b")], "lines": []}
        try:
            g = lambda v: (v[uid] if v and uid < len(v) else 0)
            dv, vt, pm, sw = (A.vec(x, [n], E_to) for x in ("Dividends", "ValidatorTrust", "ValidatorPermit", "StakeWeight"))
            tot = float(sum(sw or [])) or 1.0
            f["stored"] = {"epoch": E_to, "dividends_u16": g(dv), "vtrust_u16": g(vt), "permit": bool(g(pm)), "stake_weight_share": g(sw) / tot}
            f["lines"].append(f"Validator UID {uid} at epoch {E_to:,} (stored): dividends {_fmt(g(dv))}/65,535 (u16), validator trust "
                              f"{_fmt(g(vt))}/65,535 (u16), {'validator permit' if g(pm) else 'NO validator permit'}, "
                              f"{_pct(g(sw) / tot)} of stake weight.")
            f["stake_note"] = STAKE_NOTE
            if pair:
                E1, E2 = pair
                d1, d2 = A.vec("Dividends", [n], E1), A.vec("Dividends", [n], E2)
                f["drop"] = {"E1": E1, "E2": E2, "u16_E1": g(d1), "u16_E2": g(d2)}
                f["lines"].append(f"Dividends fell at epoch {E2:,}: stored {_fmt(g(d1))} -> {_fmt(g(d2))} u16 (epoch before: {E1:,}).")
        except CacheMiss:
            f["lines"].append("First read incomplete offline (a storage read is not in the cache).")
        f["note"] = ("Read from storage only. The replay in subtensor's epoch code adds what moved the dividends (your weights, "
                     "bonds and trust, other validators, stake) and how much each one explains.")
        f["elapsed_s"] = round(time.time() - t_all, 2)
        return f

    def route_validator(self, uid, frm, to, E_to):
        """A validator is asked about its dividends only when they dropped. When they did not and its stored Incentive
        did (a drop by the one rule; at a pinned epoch, any fall), the incentive drop is what happened, so it is
        explained as one, whatever the permit: role becomes "miner" (routed) and the incentive search's (pair, bis)
        is returned. Otherwise the dividends search's (pair, bis), for run_validator."""
        if self.role_req is not None:
            return None
        t0 = time.time()
        can = frm < E_to or self.pin is not None
        pair, bis = (self.bisect(uid, frm, to, which="Dividends", min_rel=VAL_MIN_DROP) if can else (None, {"from": frm, "to": to}))
        bis["series"] = "Dividends"
        real = pair is not None and (bis.get("method") != "pinned" or bool((bis.get("falls") or [{}])[0].get("major")))
        if real or not can:
            self._tick("bisect_s", t0)
            return pair, bis
        div_d = next((c for c in reversed(self.res["checks"]) if c["code"] == "d"), None)
        try:
            ipair, ibis = self.bisect(uid, frm, to)
        except CacheMiss:
            ipair, ibis = None, None
        self._tick("bisect_s", t0)
        if ipair is None or (pair is not None and not (ibis.get("falls") or [{}])[0].get("major")):
            # no incentive drop either (or two small falls at a pinned epoch): the validator question, with its
            # dividends search line only
            self.res["checks"] = [c for c in self.res["checks"] if c["code"] != "d" or c is div_d]
            return pair, bis
        self.res["checks"] = [c for c in self.res["checks"] if c is not div_d]
        rf = self.res.setdefault("role_facts", {})
        rf["routed"] = "incentive_drop"
        rf["dividends_search"] = {k: bis.get(k) for k in ("from", "to", "method", "u16_from", "u16_to", "n_probes", "text")}
        self.res["role"] = "miner"
        E1, E2 = ipair
        holds = "holds a validator permit" if rf.get("permit", True) else "earns dividends"
        self.check("role", "info", f"UID {uid} {holds}, but its dividends did not drop "
                   f"({_fmt(bis.get('u16_from') or 0)} -> {_fmt(bis.get('u16_to') or 0)} u16"
                   + (" at the pinned epoch" if self.pin is not None else " over the searched blocks")
                   + f"); its stored incentive did ({_fmt(ibis['drop']['u16_E1'])} -> {_fmt(ibis['drop']['u16_E2'])} u16 at epoch "
                   f"{E2:,}), so this answer explains the incentive drop.")
        return ipair, ibis

    def run_validator(self, uid, hk, frm, to, E_to, t_all, pre=None) -> dict:
        A, n = self.arch, self.netuid
        t0 = time.time()
        if pre is not None:
            pair, bis = pre
        else:
            pair, bis = (self.bisect(uid, frm, to, which="Dividends", min_rel=VAL_MIN_DROP) if frm < E_to or self.pin is not None
                         else (None, {"from": frm, "to": to}))
        bis["series"] = "Dividends"
        self._tick("bisect_s", t0)
        first = self.validator_first_read(uid, hk, E_to, pair, t_all)
        self.t["first_answer_s"] = first["elapsed_s"]
        self.res["first_read"] = first
        if self.on_first:
            self.on_first(first)
        if self.first_only:
            return self.finish(t_all)
        self.self_weight_check(uid, E_to)
        if self.validator_ghost(uid, hk, E_to):
            return self.finish(t_all)
        self.res["bisect"] = bis
        E2 = pair[1] if pair else E_to
        E1 = pair[0] if pair else None
        if E1 and E1 < (self.res.get("registered_at") or 0):
            self.check("b", "info", f"Epoch {E1:,} ran before this hotkey registered at block {self.res['registered_at']:,}: its "
                       f"stored dividends belonged to the UID's previous holder, so only epoch {E2:,} is examined.")
            E1 = None
        self.res["epochs"] = {"E1": E1, "E2": E2}
        t0 = time.time()
        kind2, spec2, tag2, has2 = self.engine_for(E2)
        spec1 = A.spec(E1 - 1) if E1 else None
        tag1 = N.tag_for_spec(spec1) if spec1 else None
        g = lambda v: (v[uid] if v and uid < len(v) else 0)
        if kind2 != "native":
            # the python port models incentive only: answer from stored values, say so
            d2v, t2v = A.vec("Dividends", [n], E2), A.vec("ValidatorTrust", [n], E2)
            self.res["engine"] = {"kind": "storage", "label": f"stored values only: no native runner for spec {spec2} "
                                  f"({getattr(self, 'fallback_reason', tag2)}), and the python port does not model dividends",
                                  "spec_E2": spec2, "tag_E2": tag2, "native_runner_for_spec": has2, "spec_E1": spec1, "tag_E1": tag1}
            self.res["pay"] = {"metric": "dividends", "E2": {"block": E2, "chain_u16": g(d2v), "chain_rao": None}}
            if E1:
                d1v, t1v = A.vec("Dividends", [n], E1), A.vec("ValidatorTrust", [n], E1)
                self.res["pay"]["E1"] = {"block": E1, "chain_u16": g(d1v), "chain_rao": None}
                self.verdict("validator_dividends_unreplayed", f"Your dividends as validator UID {uid} fell at epoch {E2:,} "
                             f"({_fmt(g(d1v))} -> {_fmt(g(d2v))} u16; validator trust {_fmt(g(t1v))} -> {_fmt(g(t2v))} u16). No native "
                             f"runner for this runtime, so the causes were not replayed.", single_cause=False)
            else:
                self.verdict("validator_steady", f"Validator UID {uid}: dividends {_fmt(g(d2v))}/65,535 u16 and validator trust "
                             f"{_fmt(g(t2v))}/65,535 u16 at epoch {E2:,} (stored); no drop ({DROP_RULE}) in the window.")
            return self.finish(t_all)
        d2 = A.native_dump(n, E2)
        d1 = A.native_dump(n, E1) if E1 else None
        self._tick("fetch_s", t0); t0 = time.time()
        eng = NativeEngine(A, d1, d2, tag2, tag1)
        eng.metric = "dividends"
        chk2 = eng.check(2)
        if not chk2["exact"]:
            self.res["native_mismatch"] = chk2
        self.res["engine"] = {"kind": "native", "label": eng.label, "spec_E2": spec2, "tag_E2": tag2, "native_runner_for_spec": has2,
                              "spec_E1": spec1, "tag_E1": tag1, "native_runner_for_spec_E1": bool(tag1 and N.runner_path(tag1).exists()),
                              "fallback_reason": None}
        self.res["match"] = {"E2": chk2, "E1": eng.check(1) if E1 else None}
        v2 = eng.vview(eng.d2, tag2, uid)
        v1 = eng.vview(eng.d1, tag1, uid) if E1 and eng.base1 is not None else None
        self.res["trace"] = {"E2": v2.pop("trace", None), "E1": v1.pop("trace", None) if v1 else None, "row": True}
        o2 = eng.vout(eng.d2, tag2)
        chain_div2 = N.vec(eng.d2["chain_at_E"].get("Dividends"), 2) or []
        self._tick("replay_s", t0)
        self.res["pay"] = {"metric": "dividends", "E2": {"block": E2, "chain_u16": g(chain_div2), "chain_rao": None,
                                                         "replay_rao": o2["emit_v"].get(eng.d2["hotkeys"][uid])}}
        me2, me1 = v2.get("self") or {}, (v1 or {}).get("self")
        me2["vtrust_u16"] = o2["vt"][uid] if uid < len(o2["vt"]) else None   # the stored u16, not the trace's float
        me2["dividends_u16"] = o2["div"][uid] if uid < len(o2["div"]) else None
        if me1 is not None:
            o1 = eng.vout(eng.d1, tag1)
            me1["vtrust_u16"] = o1["vt"][uid] if uid < len(o1["vt"]) else None
            me1["dividends_u16"] = o1["div"][uid] if uid < len(o1["div"]) else None
        self.res["validator"] = {"E2": me2, "E1": me1, "src": {k: v2.get("src", {}).get(k) for k in ("vtrust", "dividends", "clipped", "ema_bonds", "consensus")}}
        self.validator_checks(uid, me1, me2, v2)
        if not E1:
            self.validator_state_verdict(uid, E2, me2, g(chain_div2), o2["emit_v"].get(eng.d2["hotkeys"][uid]), bis, v2)
            return self.finish(t_all)
        t0 = time.time()
        self.drop(eng, uid, E1, E2, v1, v2)
        self._tick("counterfactual_s", t0)
        return self.finish(t_all)

    def self_weight_check(self, uid, E):
        """A validator's UID can also carry stored incentive, usually from weighting itself. Say where it comes from, so
        it is never read as miner pay."""
        try:
            inc = self.arch.incentive(self.netuid, E)
            vs = self.stored_rows(E, uid)
        except CacheMiss:
            return
        i = (inc[uid] or 0) if inc and uid < len(inc) else 0
        if not i:
            return
        on = [v for v in vs if v["w_on_uid"] > 0]
        own = [v for v in on if v["uid"] == uid]
        if own and len(on) == 1:
            txt = (f"UID {uid}'s stored incentive at epoch {E:,} ({_fmt(i)}/65,535 u16) comes only from its own weight row: it "
                   f"weights itself ({_pct(own[0]['w_on_uid'])} of its row) and no other validator weights it. That is self-weight, "
                   f"not miner pay; a validator's pay is its dividends.")
            self.res["self_weight"] = {"epoch": E, "incentive_u16": i, "w_on_self": own[0]["w_on_uid"]}
        else:
            txt = (f"UID {uid} also has stored incentive {_fmt(i)}/65,535 u16 at epoch {E:,}, from {len(on)} validator row(s) that "
                   f"weight it" + (" (its own row among them)" if own else "") + "; a validator's pay is its dividends, so this page "
                   f"explains its dividends.")
        self.check("v-self", "info", txt)

    def validator_checks(self, uid, me1, me2, v2):
        src = v2.get("src", {})
        cite = lambda k: f" ({src[k]})" if src.get(k) else ""
        u = lambda m: _fmt(m["vtrust_u16"]) if m.get("vtrust_u16") is not None else _fmt(round((m.get("vtrust") or 0) * 65535))
        if me2.get("permit") and me2.get("active"):
            self.check("v-active", "pass", f"Validator UID {uid} holds a validator permit and is active (last weights at block "
                       f"{_fmt(me2.get('last_update') or 0)}){cite('permits')}.")
        else:
            why = [] if me2.get("permit") else ["no validator permit at this epoch (permits go to the largest stakes)"]
            if not me2.get("active"):
                why.append(f"inactive: its last weights (block {_fmt(me2.get('last_update') or 0)}) are older than the activity cutoff")
            self.check("v-active", "fail", f"Validator UID {uid}: " + "; ".join(why) + f"{cite('inactive')}.")
        cs = me2.get("clipped_share")
        line = (f"Validator trust {u(me2)}/65,535 (u16){cite('vtrust')}: consensus clipping removed "
                f"{_pct(cs)} of UID {uid}'s normalised weight row{cite('clipped')}" if cs is not None else
                f"Validator trust {u(me2)}/65,535 (u16){cite('vtrust')}; UID {uid} has no weight row that reaches the epoch")
        if me1:
            line += f" (epoch before: trust {u(me1)}, clipped {_pct(me1.get('clipped_share'))})"
        tc = me2.get("top_clipped") or []
        if tc:
            line += ". Most clipped: " + "; ".join(f"UID {t['uid']} ({t['w']:.4f} of your row, consensus {t['consensus']:.4f}, kept {t['kept']:.4f})"
                                                   for t in tc[:3] if t.get("consensus") is not None)
        worse = me1 is not None and cs is not None and me1.get("clipped_share") is not None and cs - me1["clipped_share"] > 0.05
        self.check("v-trust", "fail" if (cs or 0) > 0.5 or worse else ("info" if (cs or 0) > 0.05 else "pass"), line + ".")
        st = f"Stake: {_pct(me2.get('stake_share'))} of active stake at E2" + (f" ({_pct(me1.get('stake_share'))} at E1)" if me1 else "")
        self.check("v-stake", "info", st + f"{cite('active_stake')}; dividends are shared out over validators by their bonds, so "
                   f"other validators' stake and bonds move yours too.")

    def validator_state_verdict(self, uid, E2, me, div_u16, rao, bis, v2):
        n = self.netuid
        frm, to = bis.get("from"), bis.get("to")
        lf = bis.get("largest_fall")
        lft = (f"; its largest fall was {_fmt(lf['u16_from'])} -> {_fmt(lf['u16_to'])} u16 at block {lf['to_block']:,}"
               if lf else "")
        rng = (f" No drop in its dividends ({DROP_RULE}) between blocks {frm:,} and {to:,} ({bis.get('n_probes', '?')} "
               f"epochs read){lft}." if bis.get("u16_from") is not None else "")
        if bis.get("method") == "pinned":
            rng = (f" At the pinned epoch {E2:,} its stored dividends went {_fmt(bis['u16_from'])} -> {_fmt(bis['u16_to'])} u16 from "
                   f"the epoch before: no fall.")
        u = lambda m: _fmt(m["vtrust_u16"]) if m.get("vtrust_u16") is not None else _fmt(round((m.get("vtrust") or 0) * 65535))
        if div_u16 > 0:
            txt = (f"UID {uid} is a validator on SN{n} ({_pct(me.get('stake_share'))} of active stake): it is paid in dividends, not miner "
                   f"incentive, so no validator weighting it is expected. At epoch {E2:,} its dividends are {_fmt(div_u16)}/65,535 u16"
                   + (f" ({_fmt(rao)} rao of validator emission this epoch)" if rao is not None else "")
                   + f", validator trust {u(me)}/65,535 u16, and consensus clipping removed {_pct(me.get('clipped_share'))} "
                     f"of its weight row." + rng)
            self.verdict("validator_steady", txt, single_cause=None)
            return
        why = []
        if not me.get("permit"):
            why.append("it holds no validator permit (permits go to the largest stakes, up to the subnet's max validators)")
        if not me.get("active"):
            why.append(f"it is inactive: its last weights (block {_fmt(me.get('last_update') or 0)}) are older than the activity cutoff")
        if me.get("permit") and me.get("active") and (me.get("vtrust") or 0) == 0:
            why.append("consensus clipping removed every weight it set (validator trust 0)")
        if me.get("permit") and me.get("active") and not me.get("bonds_sum"):
            why.append("it has no bonds yet: dividends come from bonds, an EMA that builds up over epochs after it starts weighting")
        txt = (f"Validator UID {uid} earns no dividends at epoch {E2:,}: " + ("; ".join(why) if why else "no single reason found in the trace")
               + "." + rng)
        self.verdict("validator_no_dividends", txt, single_cause=None)

    def compose_validator_verdict(self, uid, E1, E2, a, b, singles, steps, cur, attrib, rao_a, rao_b):
        top = singles[0] if singles else None
        at = {(x.get("validator"), x.get("name")): x for x in attrib}

        def how(s):
            inp = s["input"]
            if inp[0] == "row":
                x = at.get((inp[1], None)) or {}
                blk = x.get("row_change_block")
                if x.get("kind") == "reveal" and blk:
                    return f"revealed new weights at block {blk:,}"
                if blk:
                    return f"set new weights at block {blk:,}" + (f" (extrinsic {', '.join(x['extrinsics'])})" if x.get("extrinsics") else "")
                if s.get("active_E1") and s.get("active_E2") is False:
                    return "stopped setting weights and went past the activity cutoff"
                return "changed its weight row"
            if inp[0] == "stake":
                return f"stake changed ({_pct(s.get('stake_share_E1'))} -> {_pct(s.get('stake_share_E2'))} of active stake)"
            if inp[0] == "bonds":
                return f"bond row changed (sum {_fmt(s.get('bonds_u16_sum_E1') or 0)} -> {_fmt(s.get('bonds_u16_sum_E2') or 0)} u16)"
            if inp[0] == "hyper":
                return f"hyperparameter {inp[1]} changed {s['E1']} -> {s['E2']}"
            return f"runtime changed spec {s.get('spec_E1')} -> {s.get('spec_E2')}"

        def who(s):
            inp = s["input"]
            if inp[0] in ("row", "stake", "bonds"):
                if inp[1] == uid:
                    return {"row": "Your own validator row", "stake": "Your own", "bonds": "Your own"}[inp[0]]
                return f"Validator UID {inp[1]} ({_pct(s.get('stake_share_E2') or s.get('stake_share_E1'))} of active stake)"
            return "The subnet" if inp[0] == "hyper" else "The chain"

        def phrase(s):
            w, h = who(s), how(s)
            if s["input"][0] == "row" and s["input"][1] == uid:
                return "You " + h.replace("its weight row", "your weight row")
            return f"{w} {h}"

        rao_txt = lambda r: f", {_fmt(r['rao'])} rao" if r.get("rao") is not None else ""
        drop_txt = f"{_fmt(a)} -> {_fmt(b)} u16" + (f", {_fmt(rao_a)} -> {_fmt(rao_b)} rao of validator emission" if rao_a is not None and rao_b is not None else "")
        head = f"Your dividends as validator UID {uid} fell at epoch {E2:,} ({drop_txt})"
        side = lambda s: ("you" if s["input"][0] in ("row", "stake", "bonds") and s["input"][1] == uid else
                          "them" if s["input"][0] in ("row", "stake", "bonds") else "subnet" if s["input"][0] == "hyper" else "chain")
        if top and top["restored"] >= TARGET:
            more = " (more than the whole drop)" if top["restored"] > 1.0001 else ""
            txt = f"{head}. {phrase(top)}; undoing that one input restores {_pct(top['restored'])} of the drop{more} ({_fmt(top['u16'])} u16{rao_txt(top)})."
            k = top["input"][0]
            cls = {"row": "validator_dividends_weights", "stake": "validator_dividends_stake", "bonds": "validator_dividends_bonds",
                   "hyper": "hyperparameter", "runtime": "runtime"}[k]
            self.verdict(cls, txt, single_cause=True, side=side(top))
        elif steps and cur >= TARGET:
            ss = {tuple(s["input"]): s for s in singles}
            parts = [f"{phrase(ss[tuple(st['input'])])} (alone {_alone(ss[tuple(st['input'])]['restored'])})" for st in steps]
            txt = (f"{head}. No single input explains it: {best_alone_words(top['restored'] if top else 0)}. Together "
                   f"{len(steps)} inputs restore {_pct(cur)} ({_fmt(steps[-1]['u16'])} u16{rao_txt(steps[-1])}): " + "; ".join(parts) + ".")
            sides = {side(ss[tuple(st["input"])]) for st in steps}
            self.verdict("validator_dividends_set", txt, single_cause=False, set_size=len(steps), side=sides.pop() if len(sides) == 1 else "mixed")
        else:
            g = self.res.get("groups", {})
            txt = (f"{head}; no tested input or set of up to {GREEDY_STEPS} inputs restores 90% (best set {_pct(cur)}; all weight rows "
                   f"{_pct(g.get('all_weight_rows', {}).get('restored'))}, everything tested {_pct(g.get('everything_tested', {}).get('restored'))}).")
            self.verdict("validator_dividends_unexplained", txt, single_cause=False)
        me = self.res.get("validator") or {}
        m1, m2 = me.get("E1") or {}, me.get("E2") or {}
        if m1 and m2:
            u = lambda m: _fmt(m["vtrust_u16"]) if m.get("vtrust_u16") is not None else _fmt(round((m.get("vtrust") or 0) * 65535))
            self.res["verdict"]["context"] = (f"Validator trust {u(m1)} -> {u(m2)} u16; share of your row clipped by "
                                              f"consensus {_pct(m1.get('clipped_share'))} -> {_pct(m2.get('clipped_share'))}; your stake "
                                              f"{_pct(m1.get('stake_share'))} -> {_pct(m2.get('stake_share'))} of active stake.")
            self.res["verdict"]["text"] += " " + self.res["verdict"]["context"]

    # ------------------------------------------------------------------ (d) the drop search
    def bisect(self, uid, frm, to, which: str = "Incentive", min_rel: float | None = None):
        """Find the epoch where the UID's stored value (Incentive; Dividends for a validator) fell most inside (frm, to].

        Reads the stored value at every epoch of the window (and at frm, the epoch in force when the window opens), so a
        drop in the middle of the window is found even when the value at the end is higher than at the start. The pay
        index answers the epochs it covers (on the hosted page in memory; from the CLI one request to the hosted index,
        and the pair it picks is then read again from the archive); the archive answers the rest. A fall counts when it
        is a drop by the one rule (DROP_RULE: more than 30% from at least 1,000 u16, the pay index's rule); the newest
        drop is explained, so the answer is the UID's latest drop, as on the hosted page and /drops (_falls). No drop:
        none is replayed, and the search line names the window's largest fall and how to pin it."""
        A, n = self.arch, self.netuid
        min_rel = MIN_REL_DROP if min_rel is None else min_rel
        if self.pin is not None:
            return self.pinned(uid, to, which, min_rel)
        reg = self.res.get("registered_at") or 0
        # when the window starts at this hotkey's registration, the value stored at frm was the previous holder's
        baseline = not (reg and frm <= reg)
        pts = A.pay_points(n, uid, frm, to, which, baseline=baseline)
        if any(p[2] == "index" for p in pts) and getattr(A, "index_url", None):
            falls = _falls(pts, min_rel)
            if falls:  # the hosted index named a drop: read both values from the archive before trusting it
                f = falls[0]
                chk = [A.pay_value(n, uid, f[k], which, chain=True)[0] for k in ("from_block", "to_block")]
                if chk != [f["u16_from"], f["u16_to"]]:
                    A.index_url = None; A._hosted.clear()
                    self.check("d", "info", f"The hosted pay index disagreed with the archive at blocks {f['from_block']:,} and "
                               f"{f['to_block']:,}; every epoch was read from the archive instead.")
                    pts = A.pay_points(n, uid, frm, to, which, baseline=baseline)
        falls = _falls(pts, min_rel)
        nidx = sum(1 for p in pts if p[2] == "index")
        bis = {"from": frm, "to": to, "method": "scan", "which": which, "u16_from": pts[0][1] if pts else None,
               "u16_to": pts[-1][1] if pts else None, "probes": [[p[0], p[1]] for p in pts], "n_probes": len(pts),
               "index_reads": nidx, "archive_reads": len(pts) - nidx, "rule": DROP_RULE, "falls": falls[:5]}
        src = ("the pay index" if nidx == len(pts) else "the archive" if not nidx else f"the pay index ({nidx}) and the archive ({len(pts) - nidx})")
        what = "dividends" if which == "Dividends" else "incentive"
        span = f"blocks {frm:,}..{to:,}: stored {what} read at {len(pts)} epoch{'s' if len(pts) != 1 else ''} from {src}"
        if not falls:
            bis["largest_fall"] = largest_fall(pts)
            bis["text"] = search_text(span, falls, min_rel, None, bis["u16_from"], bis["u16_to"], pts)
            self.check("d", "pass", bis["text"])
            return None, bis
        f = falls[0]
        E2 = A.last_epoch(n, f["to_block"])
        E1 = A.last_epoch(n, E2 - 1)
        bis["drop"] = {"E1": E1, "E2": E2, "u16_E1": f["u16_from"], "u16_E2": f["u16_to"]}
        bis["text"] = search_text(span, falls, min_rel, E2)
        self.check("d", "info", bis["text"])
        return (E1, E2), bis

    def pinned(self, uid, to, which: str, min_rel: float):
        """The drop "search" when the epoch is given (--epoch, the page's ?e=): no search. The stored value at the pinned
        epoch E2 and at the block before it (which still holds the epoch before, E1), so the pair is E1 -> E2 whether or
        not it fell; a fall of at least min_rel (and MIN_U16_DROP) is replayed, anything else is said as it is."""
        A, n = self.arch, self.netuid
        E2 = A.last_epoch(n, to)
        pts = A.pay_points(n, uid, E2 - 1, E2, which, baseline=True)
        a, b = pts[0][1], pts[-1][1]
        try:
            E1 = A.last_epoch(n, E2 - 1)
        except CacheMiss:
            E1 = None
        nidx = sum(1 for p in pts if p[2] == "index")
        what = "dividends" if which == "Dividends" else "incentive"
        d = a - b
        fell = bool(E1) and pin_fell(a, b)
        fall = {"from_block": E1, "to_block": E2, "u16_from": a, "u16_to": b, "fall": d}
        if fell:
            fall["major"] = _major(fall)
        bis = {"from": E1 or E2 - 1, "to": E2, "method": "pinned", "pinned": E2, "pin_source": self.pin_source, "which": which,
               "u16_from": a, "u16_to": b, "probes": [[E1 or E2 - 1, a], [E2, b]], "n_probes": 2, "index_reads": nidx,
               "archive_reads": len(pts) - nidx, "rule": DROP_RULE,
               "falls": [fall] if fell else [],
               "text": pin_text(E1, E2, a, b, what, self.pin_source, min_rel)}
        if not fell:
            self.check("d", "pass", bis["text"])
            return None, bis
        bis["drop"] = {"E1": E1, "E2": E2, "u16_E1": a, "u16_E2": b}
        self.check("d", "info", bis["text"])
        return (E1, E2), bis

    # ------------------------------------------------------------------ run
    def run(self) -> dict:
        t_all = time.time()
        t0 = time.time()
        ident = self.identity()
        self._tick("identity_s", t0)
        if ident is None:
            return self.finish(t_all)
        uid, hk, frm, to, E_to = ident
        n = self.netuid
        self.res["role"] = self.detect_role(uid, frm, to)
        pre = None
        if self.res["role"] == "validator":
            pre = self.route_validator(uid, frm, to, E_to)
            if self.res["role"] == "validator":
                return self.run_validator(uid, hk, frm, to, E_to, t_all, pre=pre)
        t0 = time.time()
        if pre is not None:
            pair, bis = pre
        else:
            pair, bis = self.bisect(uid, frm, to) if frm < E_to or self.pin is not None else (None, {"from": frm, "to": to})
        self._tick("bisect_s", t0)
        # ---- phase 1: the first read from storage, out before any replay
        t0 = time.time()
        first = self.first_read(uid, hk, E_to, pair, bis, t_all)
        self._tick("first_read_s", t0)
        self.t["first_answer_s"] = first["elapsed_s"]
        self.res["first_read"] = first
        if self.on_first:
            self.on_first(first)
        if self.first_only:
            return self.finish(t_all)
        # a validator's own reveal order is its dividends' story; a routed incentive drop is asked about its incentive
        if not (self.res.get("role_facts") or {}).get("routed") and self.validator_ghost(uid, hk, E_to):
            return self.finish(t_all)
        self.res["bisect"] = bis
        E2 = pair[1] if pair else E_to
        E1 = pair[0] if pair else None
        if E1 and E1 < (self.res.get("registered_at") or 0):
            # the epoch before the change ran before this hotkey registered: the pay it stored was the previous holder's
            self.check("b", "info", f"Epoch {E1:,} ran before this hotkey registered at block {self.res['registered_at']:,}: its stored "
                       f"pay belonged to the UID's previous holder, so only epoch {E2:,} is examined.")
            E1 = None
        self.res["epochs"] = {"E1": E1, "E2": E2}
        # ---- fetch and replay E2 (and E1)
        t0 = time.time()
        kind2, spec2, tag2, has2 = self.engine_for(E2)
        spec1 = self.arch.spec(E1 - 1) if E1 else None
        tag1 = N.tag_for_spec(spec1) if spec1 else None
        eng = None
        if kind2 == "native":
            d2 = self.arch.native_dump(n, E2)
            d1 = self.arch.native_dump(n, E1) if E1 else None
            self._tick("fetch_s", t0); t0 = time.time()
            eng = NativeEngine(self.arch, d1, d2, tag2, tag1)
            chk2 = eng.check(2)
            if not chk2["exact"] and self.want == "auto":
                self.res["native_mismatch"] = chk2
                kind2 = "python"
        if kind2 == "python":
            x2 = self.arch.lean_inputs(n, E2)
            x1 = self.arch.lean_inputs(n, E1) if E1 else None
            self._tick("fetch_s", t0); t0 = time.time()
            eng = PythonEngine(x1, x2)
            chk2 = PythonEngine.check(x2)
        chk1 = None
        if E1:
            if eng.kind == "native":
                chk1 = eng.check(1)
            else:
                chk1 = PythonEngine.check(eng.x1)
        if eng.kind == "python" and self.want == "auto":
            why_py = getattr(self, "fallback_reason", None) or ("the native replay did not match the chain at E2"
                                                               if self.res.get("native_mismatch") else f"no native runner for {tag2}")
            eng.label = f"{FALLBACK} ({why_py}); python yumareplay port"
            print(f"yuma: {eng.label}", file=sys.stderr, flush=True)
        self.res["engine"] = {"kind": eng.kind, "label": eng.label, "spec_E2": spec2, "tag_E2": tag2,
                              "native_runner_for_spec": has2, "spec_E1": spec1, "tag_E1": tag1,
                              "native_runner_for_spec_E1": bool(tag1 and N.runner_path(tag1).exists()),
                              "fallback_reason": getattr(self, "fallback_reason", None)}
        self.res["match"] = {"E2": chk2, "E1": chk1}
        # ---- view at E2 (and E1)
        if eng.kind == "native":
            v2 = eng.view(eng.d2, tag2, uid)
            v1 = eng.view(eng.d1, tag1, uid) if E1 and eng.base1 is not None else None
            self.res["trace"] = {"E2": v2.pop("trace", None), "E1": v1.pop("trace", None) if v1 else None}
            chain2 = eng.d2["chain_at_E"].get(f"Incentive[{eng.idx}]")
            c2 = (N.vec(chain2, 2) or [0] * (uid + 1))[uid] if chain2 else None
            rao2 = (eng.d2["chain_miner_events"].get(str(eng.idx)) or [None] * (uid + 1))[uid] if eng.d2["chain_miner_events"] else None
        else:
            v2 = view_from_python(eng.x2, uid)
            v1 = view_from_python(eng.x1, uid) if E1 else None
            c2, rao2 = int(chain_u16(eng.x2)[uid]), None
        self._tick("replay_s", t0)
        self.res["pay"] = {"E2": {"block": E2, "chain_u16": c2, "chain_rao": rao2}}
        # ---- (c)
        cls_c, txt_c, facts = self.who_weights(v2, uid, E2)
        self.res["who_weights"] = facts
        if cls_c and not E1:
            t0 = time.time()
            top = [v["uid"] for v in facts["top_validators"][:4]]
            lo = max(self.res.get("registered_at") or frm, frm)
            if self.pin is not None:  # a pinned epoch reads no window: sample the ~7 days before it, as the default would
                lo = max(self.res.get("registered_at") or 0, E2 - DEFAULT_WINDOW)
            facts["history"] = self.last_weight_samples(top, uid, lo, E2)
            never = [v for v in top if not facts["history"][str(v)]["weighted_you_at"]]
            self._tick("history_s", t0)
            extra = ""
            nb = len(facts["history"][str(top[0])]["sampled_blocks"]) if top else 0
            if never and cls_c == "nobody_weights_you" and len(never) == len(top):
                share = sum(t["stake_share"] for t in facts["top_validators"] if t["uid"] in never)
                extra = (f" None of the top {len(never)} validators ({_pct(share)} of active stake) weighted UID {uid} at any of "
                         f"{nb} sampled blocks from {lo:,} to {E2:,}.")
            else:
                parts = []
                for t in facts["top_validators"][:4]:
                    h = facts["history"][str(t["uid"])]
                    if h["last_seen"] is None:
                        parts.append(f"UID {t['uid']} never ({nb} samples)")
                    elif t["w_raw_on_uid"] == 0:
                        parts.append(f"UID {t['uid']} last at block {h['last_seen']:,} ({_fmt(h['last_weight_u16'])}/65,535), not at E")
                    else:
                        parts.append(f"UID {t['uid']} still ({_fmt(h['last_weight_u16'])}/65,535)")
                extra = f" Weight-history samples {lo:,}..{E2:,} (Weights rows on UID {uid}): " + "; ".join(parts) + "."
            self.verdict(cls_c, txt_c + extra)
            if cls_c == "nobody_weights_you" and hk:
                try:  # the next step only the chain can give: is an axon served for this hotkey at all?
                    self.res["axon"] = ax = axon_info(self.arch, n, hk, E2)
                    self.check("axon", "info", axon_words(ax))
                except Exception:  # noqa: BLE001 - offline without the read cached, or the archive refused it
                    pass
            if cls_c == "commit_reveal_mask":
                self.check("honesty", "info", "The Weights rows in storage still show these validators weighting UID "
                           f"{uid}; the commit-reveal mask that drops those weights is applied inside the epoch "
                           f"({v2.get('src', {}).get('cr_mask', 'run_epoch.rs')}), from their pending commits.")
            else:
                self.check("honesty", "info", "Reading the Weights rows in storage gives the same answer here; the replay adds the "
                           "chain match and the epoch step that zeroes the pay" + (" (run_epoch.rs lines above)." if eng.kind == "native" else "."))
            return self.finish(t_all)
        if not E1:
            u = c2
            if bis.get("drop"):  # it fell, but the epoch before belonged to the UID's previous holder
                txt = (f"UID {uid}'s hotkey registered at block {self.res.get('registered_at') or 0:,}, after epoch "
                       f"{bis['drop']['E1']:,}: the pay stored there was the previous holder's, so there is no earlier pay of "
                       f"this hotkey to compare. At epoch {E2:,} it is {_fmt(u) if u is not None else '?'} u16.")
            elif bis.get("method") == "pinned":
                txt = (f"No pay drop for UID {uid} at the pinned epoch {E2:,}: its stored incentive went {_fmt(bis['u16_from'])} -> "
                       f"{_fmt(bis['u16_to'])} u16 from the epoch before: it did not fall.")
            else:
                lf = bis.get("largest_fall")
                lft = (f"; its largest fall was {_fmt(lf['u16_from'])} -> {_fmt(lf['u16_to'])} u16 at block {lf['to_block']:,}"
                       if lf else "")
                txt = (f"No pay drop for UID {uid} between blocks {frm:,} and {to:,}: no drop ({DROP_RULE}) in its stored "
                       f"incentive ({bis.get('n_probes', '?')} epochs read){lft}. At epoch {E2:,} it is "
                       f"{_fmt(u) if u is not None else '?'} u16.")
            self.verdict("no_drop", txt)
            return self.finish(t_all)
        # ---- (d) counterfactuals
        t0 = time.time()
        self.drop(eng, uid, E1, E2, v1, v2)
        self._tick("counterfactual_s", t0)
        return self.finish(t_all)

    def drop(self, eng, uid, E1, E2, v1, v2):
        n = self.netuid
        val = self.res.get("role") == "validator"
        if val:  # a validator's pay: Dividends (u16) and its validator emission (rao), replayed
            o1 = eng.vout(eng.d1, eng.tag1) if eng.base1 is not None else None
            o2 = eng.vout(eng.d2, eng.tag2)
            cd1 = N.vec(eng.d1["chain_at_E"].get("Dividends"), 2) or [0] * (uid + 1)
            a = o1["div"][uid] if o1 else cd1[uid]
            b = o2["div"][uid]
            rao_a = o1["emit_v"].get(eng.d1["hotkeys"][uid]) if o1 else None
            rao_b = o2["emit_v"].get(eng.d2["hotkeys"][uid])
            cands = eng.candidates(uid, v1, v2) + eng.bonds_candidates(uid)
            for c in cands:  # a validator's weight on its own UID is no part of its dividends
                for k in ("w_uid_E1", "w_uid_E2", "w_uid_u16_E1", "w_uid_u16_E2"):
                    c.pop(k, None)
            cr = bool(eng.d2["flags"].get("commit_reveal"))
            self.res["pay"]["E1"] = {"block": E1, "chain_u16": cd1[uid] if uid < len(cd1) else 0, "chain_rao": None, "replay_rao": rao_a}
            self.res["pay"]["replay"] = {"E1_u16": a, "E2_u16": b, "E1_rao": rao_a, "E2_rao": rao_b}
        elif eng.kind == "native":
            a = (eng.base1["inc"][uid] if eng.base1 else (N.vec(eng.d1["chain_at_E"].get(f"Incentive[{eng.idx}]"), 2) or [0] * (uid + 1))[uid])
            b = eng.base2["inc"][uid]
            rao_a = (eng.d1["chain_miner_events"].get(str(eng.idx)) or [None] * (uid + 1))[uid] if eng.d1["chain_miner_events"] else None
            rao_b = (eng.base2["rao"] or [None] * (uid + 1))[uid]
            cands = eng.candidates(uid, v1, v2)
            cr = bool(eng.d2["flags"].get("commit_reveal"))
        else:
            a, b = eng.u16(eng.x1, uid), eng.u16(eng.x2, uid)
            rao_a = rao_b = None
            cands = eng.candidates(uid)
            cr = bool(eng.x2.meta.get("commit_reveal"))
        if not val:
            c1 = (eng.chain_u16(eng.x1, uid) if eng.kind == "python" else
                  (N.vec(eng.d1["chain_at_E"].get(f"Incentive[{eng.idx}]"), 2) or [0] * (uid + 1))[uid])
            self.res["pay"]["E1"] = {"block": E1, "chain_u16": c1, "chain_rao": rao_a}
            self.res["pay"]["replay"] = {"E1_u16": a, "E2_u16": b, "E1_rao": rao_a, "E2_rao": rao_b}
            if eng.kind == "native":  # the miner budget of each epoch: what a rao gap between an undo and E1 is not
                mb = lambda d: ((d or {}).get("budgets") or {}).get("miner")
                self.res["pay"]["miner_budget_rao"] = {"E1": mb(eng.d1), "E2": mb(eng.d2)}
        if not val and v1 and v1.get("validators"):  # the share of active stake that weighted the UID at E1 (together_text)
            self.res["who_weights_E1"] = {"epoch": E1, "stake_weighting_uid": sum(
                v["stake_share"] for v in v1["validators"] if v["stake_share"] > 0 and v["w_on_uid"] > 0)}
        delta = a - b
        self.res["commit_reveal"] = cr
        if delta <= 0:
            self.verdict("no_drop", f"Replayed {'dividends' if val else 'pay'} of UID {uid} did not fall from epoch {E1:,} to {E2:,} ({a} -> {b} u16).")
            return
        share = lambda u: (u - b) / delta
        singles = []
        for c in cands:
            r = eng.run([c["input"]], uid)
            singles.append({**c, "input": list(c["input"]), "u16": r["u16"], "rao": r["rao"], "restored": round(share(r["u16"]), 6)})
        singles.sort(key=lambda s: -s["restored"])
        self.res["singles"] = singles
        # groups
        groups = {}
        rows = [tuple(s["input"]) for s in singles if s["input"][0] == "row"]
        stakes = [tuple(s["input"]) for s in singles if s["input"][0] == "stake"]
        hypers = [tuple(s["input"]) for s in singles if s["input"][0] == "hyper"]
        bonds = [tuple(s["input"]) for s in singles if s["input"][0] == "bonds"]
        for name, inp in (("all_weight_rows", rows), ("all_stake", stakes), ("all_hyperparameters", hypers),
                          ("everything_tested", rows + stakes + hypers + bonds)):
            if inp:
                r = eng.run(inp, uid)
                groups[name] = {"n_inputs": len(inp), "u16": r["u16"], "rao": r["rao"], "restored": round(share(r["u16"]), 6)}
        self.res["groups"] = groups
        # greedy minimal set
        pool = [tuple(s["input"]) for s in singles if abs(s["restored"]) > 1e-9]
        moved = [tuple(s["input"]) for s in singles if s["input"][0] == "row" and
                 (s.get("row_changed") if val else s.get("w_uid_E1") != s.get("w_uid_E2"))]
        for m in sorted(moved, key=lambda i: -next(s.get("stake_share_E2", 0) or 0 for s in singles if tuple(s["input"]) == i)):
            if m not in pool: pool.append(m)
        pool = pool[:GREEDY_POOL]
        chosen, steps, cur = [], [], 0.0
        while pool and len(steps) < GREEDY_STEPS and cur < TARGET:
            best, bu = None, None
            for inp in pool:
                r = eng.run(chosen + [inp], uid)
                if bu is None or share(r["u16"]) > share(bu["u16"]):
                    best, bu = inp, r
            chosen.append(best); pool.remove(best)
            cur = share(bu["u16"])
            steps.append({"input": list(best), "u16": bu["u16"], "rao": bu["rao"], "restored": round(cur, 6)})
        # inputs that could replace the last step and still reach the target (greedy picks one of a tie)
        alts = []
        if len(steps) >= 2 and cur >= TARGET:
            for inp in pool:
                r = eng.run(chosen[:-1] + [inp], uid)
                if share(r["u16"]) >= TARGET:
                    alts.append({"input": list(inp), "u16": r["u16"], "rao": r["rao"], "restored": round(share(r["u16"]), 6)})
        self.res["minimal_set"] = {"steps": steps, "reached": cur >= TARGET, "restored": round(cur, 6), "target": TARGET,
                                   "size": len(steps) if cur >= TARGET else None, "pool": len(pool) + len(chosen),
                                   "last_step_alternatives": alts}
        # attribution
        attrib = []
        named = [tuple(s["input"]) for s in steps] or ([tuple(singles[0]["input"])] if singles else [])
        # every validator the evidence table lists (in the set, or bringing back 1% or more alone; at most 5, as the
        # page shows them) gets its row changes traced, so the table's E1 -> E2 weights match the On chain section
        for t in table_rows(singles, self.res["minimal_set"]):
            if tuple(t["input"]) not in named and t["input"][0] in ("row", "hyper", "runtime"):
                named.append(tuple(t["input"]))
        for i, inp in enumerate(named[:8]):
            s = next(x for x in singles if tuple(x["input"]) == inp)
            if inp[0] == "row":
                try:
                    attrib.append(attribute_row(self.arch, n, inp[1], s["hotkey"], uid, E1, E2, cr))
                except CacheMiss:
                    if i < len(steps) or (not steps and i == 0):  # the set's own rows were always traced: still required
                        raise
            elif inp[0] == "hyper":
                attrib.append(attribute_hyper(self.arch, n, inp[1], E1, E2))
            elif inp[0] == "runtime":
                attrib.append(attribute_runtime(self.arch, E1, E2))
        self.res["attribution"] = attrib
        # weight-history reading (what a person reading weight-history pages would name)
        wh = [s for s in singles if s["input"][0] == "row" and (s.get("w_uid_E1") or 0) > (s.get("w_uid_E2") or 0)]
        if val:
            self.cause_checks(eng, uid, E1, E2, singles, v1, None)
            self.compose_validator_verdict(uid, E1, E2, a, b, singles, steps, cur, attrib, rao_a, rao_b)
            return
        if wh:
            pick = max(wh, key=lambda s: (s.get("stake_share_E2") or 0) * ((s["w_uid_E1"] or 0) - (s["w_uid_E2"] or 0)))
            self.res["weight_history_reading"] = {"validator": pick["validator"], "restored": pick["restored"],
                                                  "same_as_replay_top": bool(singles and singles[0]["input"] == pick["input"])}
        # other cause classes
        self.cause_checks(eng, uid, E1, E2, singles, v1, v2)
        self.compose_drop_verdict(uid, E1, E2, a, b, singles, steps, cur, attrib, cr, rao_a, rao_b)

    def cause_checks(self, eng, uid, E1, E2, singles, v1, v2):
        hy = [s for s in singles if s["input"][0] == "hyper"]
        if hy:
            self.check("e-hyper", "info", "Hyperparameters that changed between E1 and E2: " +
                       "; ".join(f"{s['name']} {s['E1']} -> {s['E2']} (undo restores {_pct(s['restored'])})" for s in hy))
        else:
            what = "all subnet hyperparameters the epoch reads" if eng.kind == "native" else "kappa and activity cutoff (python engine reads only these)"
            self.check("e-hyper", "pass", f"No hyperparameter change between E1 and E2 ({what}).")
        sp1, sp2 = self.res["engine"]["spec_E1"], self.res["engine"]["spec_E2"]
        rt = [s for s in singles if s["input"][0] == "runtime"]
        if sp1 != sp2:
            if rt:
                self.check("e-runtime", "info", f"Runtime changed {sp1} -> {sp2} between E1 and E2; replaying E2 with the {sp1} "
                           f"runtime restores {_pct(rt[0]['restored'])}.")
            else:
                self.check("e-runtime", "info", f"Runtime changed {sp1} -> {sp2} between E1 and E2; not tested "
                           f"(no native runner for {self.res['engine']['tag_E1']}).")
        else:
            self.check("e-runtime", "pass", f"Same runtime (spec {sp2}) ran E1 and E2.")
        cut = [s for s in singles if s["input"][0] == "row" and s.get("active_E1") and s.get("active_E2") is False]
        if cut:
            self.check("e-activity", "info", "Validators that went past the activity cutoff at E2 (no new weights): " +
                       ", ".join(f"UID {s['validator']} (undo restores {_pct(s['restored'])})" for s in cut[:5]))
        else:
            self.check("e-activity", "pass", "No validator holding stake went past the activity cutoff between E1 and E2.")
        if v2:
            src = v2.get("src", {})
            raw = sum(v["stake_share"] for v in v2["validators"] if v["w_on_uid"] > 0)
            clipped = sum(v["stake_share"] * (v["w_on_uid"] - v["clipped_on_uid"]) for v in v2["validators"] if v["w_on_uid"] > 0)
            line = f" ({src['clipped']})" if src.get("clipped") else ""
            if clipped > 1e-12:
                self.check("e-clipping", "info", f"At E2, consensus clipping removed stake-weighted {clipped:.6f} of UID {uid}'s weight{line}; "
                           f"consensus {v2['consensus_uid']:.6f}, {_pct(raw)} of active stake weights it.")
            else:
                self.check("e-clipping", "pass", f"At E2 no weight on UID {uid} was clipped by consensus{line}.")

    def compose_drop_verdict(self, uid, E1, E2, a, b, singles, steps, cur, attrib, cr, rao_a, rao_b):
        top = singles[0] if singles else None
        at = {(x.get("validator"), x.get("name")): x for x in attrib}

        def how(s):
            inp = s["input"]
            if inp[0] == "row":
                x = at.get((inp[1], None)) or {}
                blk = x.get("row_change_block")
                m, k = x.get("moved_at"), len((x.get("history") or {}).get("changes") or [])
                if m and k > 1:  # several updates between the epochs: name the one that moved the weight on you most
                    xt = ", ".join(m.get("extrinsics") or [])
                    i = next((j for j, c in enumerate(x["history"]["changes"]) if c["block"] == m["block"]), 0) + 1
                    return (f"{'revealed' if m['kind'] == 'reveal' else 'set'} weights at block {m['block']:,} ("
                            + (f"extrinsic {xt}; " if xt else "") + same_block_words(m.get("epoch_order"), "; ")
                            + f"update {i} of {k} between the epochs)")
                if x.get("kind") == "reveal" and blk:
                    cm = x.get("commits_consumed") or []
                    cs = ", ".join("/".join(c["extrinsics"]) or f"{c['commit_block']:,}" for c in cm[:3])
                    sb = same_block_words(x.get("epoch_order"))
                    return f"revealed weights at block {blk:,}" + (f" ({sb}" + (f"; commit {cs})" if cs else ")") if sb else
                                                                   (f" (commit {cs})" if cs else ""))
                if blk:
                    xt = ", ".join(x.get("extrinsics") or [])
                    return f"set weights at block {blk:,}" + (f" (extrinsic {xt})" if xt else "")
                if s.get("active_E1") and s.get("active_E2") is False:
                    return "stopped setting weights and went past the activity cutoff"
                return "changed its weight row"
            if inp[0] == "stake":
                return f"stake changed ({_pct(s.get('stake_share_E1'))} -> {_pct(s.get('stake_share_E2'))} of active stake)"
            if inp[0] == "hyper":
                x = at.get((None, inp[1])) or {}
                return f"hyperparameter {inp[1]} changed {s['E1']} -> {s['E2']}" + (f" at block {x['change_block']:,}" if x.get("change_block") else "")
            return f"runtime changed spec {s.get('spec_E1')} -> {s.get('spec_E2')}"

        def who(s):
            inp = s["input"]
            if inp[0] == "row" and inp[1] == uid:
                return f"UID {uid}'s own validator row (self-weight)"
            if inp[0] in ("row", "stake"):
                return f"Validator UID {inp[1]} ({_pct(s.get('stake_share_E2') or s.get('stake_share_E1'))} of active stake)"
            return "The subnet" if inp[0] == "hyper" else "The chain"

        rao_txt = lambda r: f", {_fmt(r['rao'])} rao" if r.get("rao") is not None else ""
        drop_txt = f"{_fmt(a)} -> {_fmt(b)} u16" + (f" ({_fmt(rao_a)} -> {_fmt(rao_b)} rao)" if rao_a is not None and rao_b is not None else "")
        if top and top["restored"] >= TARGET:
            txt = (f"{who(top)} {how(top)} that dropped you at epoch {E2:,} ({drop_txt}); undoing that one input restores "
                   f"{_pct(top['restored'])} ({_fmt(top['u16'])} u16{rao_txt(top)}{rao_gap(top.get('rao'), rao_a, top['restored'], E1)}).")
            cls = {"row": "validator_weights", "stake": "validator_stake", "hyper": "hyperparameter", "runtime": "runtime"}[top["input"][0]]
            ghost = next((x.get("ghost_check") for x in attrib if x.get("validator") == top["input"][1] and x.get("ghost_check", {}).get("is_ghost")), None)
            if ghost:
                cls = "ghost_commit"; txt += " " + ghost["text"] + "."
            if top["input"][0] == "row" and top.get("active_E1") and top.get("active_E2") is False:
                cls = "activity_cutoff"
            if top["input"][0] == "row" and top["input"][1] == uid:
                cls = "self_weight"
                txt = (f"UID {uid}'s stored incentive fell at epoch {E2:,} ({drop_txt}) because its own weight row on itself changed: "
                       f"that incentive was self-weight (a validator weighting its own UID), not miner pay. Undoing its own row "
                       f"brings back {_pct(top['restored'])} ({_fmt(top['u16'])} u16{rao_txt(top)}). A validator's pay is its dividends.")
            self.verdict(cls, txt, single_cause=True)
        elif steps and cur >= TARGET:
            ss = {tuple(s["input"]): s for s in singles}
            parts = []
            for st in steps:
                s = ss[tuple(st["input"])]
                parts.append(f"{who(s)} {how(s)} (alone {_alone(s['restored'])})")
            txt = (f"No single input explains the drop at epoch {E2:,} ({drop_txt}): "
                   f"{best_alone_words(top['restored'] if top else 0)}. Together {len(steps)} inputs restore {_pct(cur)} "
                   f"({_fmt(steps[-1]['u16'])} u16{rao_txt(steps[-1])}): " + "; ".join(parts) + ".")
            alts = (self.res.get("minimal_set") or {}).get("last_step_alternatives") or []
            if alts:
                kind = {"row": "weights", "stake": "stake"}
                txt += (" The last input is interchangeable: undoing instead " +
                        ", ".join(f"{kind.get(a['input'][0], a['input'][0])} of UID {a['input'][1]} ({_pct(a['restored'])})"
                                  if a["input"][0] in kind else f"{a['input'][0]} {a['input'][1]} ({_pct(a['restored'])})" for a in alts) +
                        " also completes the set.")
            kinds = {st["input"][0] for st in steps}
            cls = "validator_weights_set" if kinds == {"row"} else "mixed"
            self.verdict(cls, txt, single_cause=False, set_size=len(steps))
        else:
            g = self.res.get("groups", {})
            txt = (f"Pay dropped at epoch {E2:,} ({drop_txt}); no tested input or set of up to {GREEDY_STEPS} inputs restores 90% "
                   f"(best set {_pct(cur)}; all weight rows {_pct(g.get('all_weight_rows', {}).get('restored'))}, "
                   f"everything tested {_pct(g.get('everything_tested', {}).get('restored'))}).")
            self.verdict("unexplained", txt, single_cause=False)
        wh = self.res.get("weight_history_reading")
        if wh:
            if wh["same_as_replay_top"]:
                self.check("honesty", "info", f"A weight-history reading (largest stake x weight drop on you) names the same validator "
                           f"(UID {wh['validator']}); the replay adds how much it explains ({_pct(wh['restored'])}) and the extrinsic.")
            else:
                self.check("honesty", "info", f"A weight-history reading would name UID {wh['validator']}; undoing it restores "
                           f"{_pct(wh['restored'])}.")

    def finish(self, t_all):
        self.t["total_s"] = round(time.time() - t_all, 2)
        self.res["timings"] = self.t
        self.res["archive_reads"] = dict(self.arch.stats)
        uid = self.res.get("uid", self.who)
        E = (self.res.get("epochs") or {}).get("E2")
        cmd = f"yuma why {self.who} --netuid {self.netuid}"
        q = self.res["query"]
        if self.pin is not None:
            cmd += f" --epoch {self.pin}"
        elif q.get("from_resolved") is not None:
            cmd += f" --from {q['from_resolved']} --to {q['to_resolved']}"
        v = self.res.get("verdict")
        if v and (v.get("class", "").endswith("_set") or v.get("class") == "mixed"):
            wt = together_text(self.res)
            if wt:
                v["why_together"] = wt
        if v:
            td = what_to_do(self.res)
            if td:
                v["what_you_can_do"] = td
        self.res["reproduce"] = cmd
        self.res["link"] = "{base_url}" + f"/why/{self.netuid}/{uid}" + (f"?e={E}" if E else "")
        return self.res


def why(netuid: int, who: str, frm: int | None = None, to: int | None = None, engine: str = "auto",
        arch: Archive | None = None, on_first=None, first_only: bool = False, pin: int | None = None,
        pin_source: str = "--epoch", role: str | None = None) -> dict:
    return Why(netuid, who, frm, to, engine, arch, on_first=on_first, first_only=first_only, role=role,
               pin=pin, pin_source=pin_source).run()
