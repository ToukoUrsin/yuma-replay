"""Backtest of pre-flight: before a validator's weights take effect, predict its validator trust and dividends
at the next epoch; compare with what the chain stored at that epoch, and with persistence (its previous epoch's value).

Cases: every validator whose weight row changed during the epoch that ended at block E (the subnet's last epoch,
or --back N epochs earlier). Pre-flight state is the chain as the validator saw it when it set (non-commit-reveal: the
block before its set_weights; commit-reveal: the block before its commit), with its own new row swapped in.

Writes JSONL rows to stdout. Usage: python scripts/backtest_preflight.py [--back 0] NETUID ...
"""
from __future__ import annotations
import argparse, json, sys, time
from pathlib import Path
import numpy as np
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
from yumareplay import chain, yuma, bonds as B
from bittensor._generated import storage as S

U = 65535

def retry(f, *a, **k):
    for wait in (5, 15, 30, 60, 0):
        try:
            return f(*a, **k)
        except Exception as e:
            if not wait:
                raise
            time.sleep(wait)

def epoch_inputs_at(st, netuid, view_block, E):
    v = st.at(view_block)
    m = retry(v.subnets.metagraph, netuid=netuid)
    hp = retry(v.subnets.subnet_hyperparameters, netuid=netuid) or {}
    w = retry(v.weights.weights, netuid=netuid)
    n = len(m.neurons)
    owner_hk = str(getattr(m, "owner_hotkey", "") or "")
    owner_uid = next((int(x.uid) for x in m.neurons if str(x.hotkey) == owner_hk), -1)
    kappa = hp.get("kappa", 32767); kappa = kappa / U if kappa > 1 else float(kappa)
    x = yuma.EpochInputs(netuid=netuid, block=E, n=n, kappa=kappa, activity_cutoff=chain.activity_cutoff(hp),
        stake=[chain._amount(a.total_stake) for a in m.neurons], validator_permit=[bool(a.validator_permit) for a in m.neurons],
        last_update=[int(a.last_update) for a in m.neurons], block_at_registration=[int(a.block_at_registration) for a in m.neurons],
        weights={int(a): {int(u): float(ww) for u, ww in row.items()} for a, row in w.items()}, owner_uid=owner_uid,
        meta={"commit_reveal": bool(hp.get("commit_reveal_weights_enabled")), "hotkeys": [str(a.hotkey) for a in m.neurons]})
    return x, m

def _pending(st, netuid, block):
    out = set()
    for key, val in st.at(block).query_map(S.SubtensorModule.TimelockedWeightCommits, [netuid]):
        for c in (getattr(val, "value", val) or []):
            c = getattr(c, "value", c)
            out.add((str(c[0]), int(c[1]), int(c[3])))
    return out


def commit_blocks(st, netuid, E):
    """hotkey -> commit block of the newest commit REVEALED at E: pending one block before E and gone at E.
    (A commit is revealed at the first epoch after its drand reveal round; with reveal period 1 that is usually the
    epoch after the one it was committed in, so the newest pending commit is often not the one revealed at E.)"""
    out = {}
    try:
        before, after = retry(_pending, st, netuid, E - 1), retry(_pending, st, netuid, E)
        for hk, cb, rr in before - after:
            out[hk] = max(out.get(hk, 0), cb)
    except Exception as e:
        print(json.dumps({"netuid": netuid, "warn": "commits " + repr(e)[:120]}), file=sys.stderr)
    return out

def run(st, netuid, back):
    head = retry(st.subnets.metagraph, netuid=netuid)
    E = int(head.last_step)
    for _ in range(back):
        E = int(retry(st.at(E - 1).subnets.metagraph, netuid=netuid).last_step)
    bi = retry(chain.fetch_bond_inputs, st, netuid, E)
    if len(bi["mechanisms"]) != 1:
        print(json.dumps({"netuid": netuid, "skip": "multi-mechanism"})); return
    binp = B.BondInputs.from_dict(bi)
    mE = retry(st.at(E).subnets.metagraph, netuid=netuid)
    mprev = retry(st.at(E - 1).subnets.metagraph, netuid=netuid)    # holds the previous epoch's stored values
    E_prev = int(mprev.last_step)
    wE = retry(st.at(E).weights.weights, netuid=netuid)
    wPrev = retry(st.at(E - 1).weights.weights, netuid=netuid)
    wOld = retry(st.at(E_prev).weights.weights, netuid=netuid)    # rows as they stood when the previous epoch ran
    hpE = retry(st.at(E - 1).subnets.subnet_hyperparameters, netuid=netuid) or {}
    cr = bool(hpE.get("commit_reveal_weights_enabled"))
    hot = [str(a.hotkey) for a in mE.neurons]
    vt_chain = [x / U for x in chain._vec(retry(st.at(E).query, S.SubtensorModule.ValidatorTrust, [netuid]))]
    vt_prev = [x / U for x in chain._vec(retry(st.at(E - 1).query, S.SubtensorModule.ValidatorTrust, [netuid]))]
    dv_chain = [float(a.dividends) for a in mE.neurons]
    dv_prev = [float(a.dividends) for a in mprev.neurons]
    lu_prev = [int(a.last_update) for a in mprev.neurons]
    permit = [bool(a.validator_permit) for a in mprev.neurons]
    cbs = commit_blocks(st, netuid, E) if cr else {}
    cache = {}
    for v in range(len(mprev.neurons)):
        if not permit[v] or v >= len(mE.neurons) or hot[v] != str(mprev.neurons[v].hotkey):
            continue
        new_row = {int(u): float(w) for u, w in (wE.get(v) or {}).items()}
        old_row = {int(u): float(w) for u, w in ((wPrev if cr else wOld).get(v) or {}).items()}
        if not new_row or new_row == old_row and not cr:
            continue
        if cr:
            b = cbs.get(hot[v])
            if not b:
                continue
        else:
            b = lu_prev[v]
            if b <= E_prev:
                continue
        at = b - 1 if cr else max(b - 1, E_prev + 1)
        if at not in cache:
            cache[at] = epoch_inputs_at(st, netuid, at, E)
        x0, _ = cache[at]
        r0 = yuma.run_epoch(x0)                # the same state with the validator's old row: the delta method
        vt_base = float(r0.Wc[v].sum()) if r0.stake[v] > 0 else 0.0
        w = dict(x0.weights); w[v] = new_row
        lu = list(x0.last_update); lu[v] = b if not cr else E
        x = yuma.EpochInputs(**{**x0.__dict__, "weights": w, "last_update": lu})
        r = yuma.run_epoch(x)
        vt_pred = float(r.Wc[v].sum()) if r.stake[v] > 0 else 0.0
        try:
            br = B.run_bonds(x, r, binp, binp.mechanisms[0])
            dv_pred = float(br.dividends[v])
        except Exception:
            dv_pred = None
        row = {"netuid": netuid, "E": E, "E_prev": E_prev, "cr": cr, "uid": v, "set_block": b, "preflight_at": at,
               "lead_blocks": E - at, "row_changed": new_row != old_row,
               "vt_chain": round(vt_chain[v], 6), "vt_pred": round(vt_pred, 6), "vt_base": round(vt_base, 6), "vt_prev": round(vt_prev[v], 6),
               "dv_chain": round(dv_chain[v], 6), "dv_pred": None if dv_pred is None else round(dv_pred, 6), "dv_prev": round(dv_prev[v], 6)}
        print(json.dumps(row), flush=True)

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--back", default="0", help="epochs back, comma separated"); ap.add_argument("netuid", type=int, nargs="+")
    a = ap.parse_args()
    st = chain.connect("archive")
    for n in a.netuid:
      for back in [int(s) for s in str(a.back).split(",")]:
        try:
            run(st, n, back)
        except Exception as e:
            print(json.dumps({"netuid": n, "back": back, "error": repr(e)[:300]}), flush=True)
            try: st = chain.connect("archive")
            except Exception: pass

if __name__ == "__main__":
    main()
