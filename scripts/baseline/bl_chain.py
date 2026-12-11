"""Archive access for the baseline test: paced reads, policy-aware retries, lean epoch inputs (as s1's payout_bisect.py).

Every read goes through call(), which paces requests, waits out "Historical work rate limit exceeded" (honouring the
endpoint's retry_after when it gives one) and retries timeouts with backoff. Counters are kept so each run reports
how many archive requests and refusals it saw."""
from __future__ import annotations

import json, sys, time

import bittensor as bt
from bittensor._generated import storage as S

from yumareplay.chain import _amount, _plain, _vec, activity_cutoff
from yumareplay.yuma import U16, EpochInputs

M = S.SubtensorModule
PACE = 0.25
STATS = {"requests": 0, "policy_refusals": 0, "timeouts": 0, "other_errors": 0}


def log(**kw):
    print(json.dumps(kw), file=sys.stderr, flush=True)


def connect():
    return bt.Subtensor("archive")


def call(fn, label=""):
    policy_waits = [30, 60, 120, 240, 300, 300, 300, 300, 300, 300]
    other_waits = [3, 10, 20, 40, 60]
    pi = oi = 0
    while True:
        STATS["requests"] += 1
        time.sleep(PACE)
        try:
            return fn()
        except Exception as e:
            msg = repr(e)
            if "rate limit" in msg.lower() or type(e).__name__ == "RpcPolicyError":
                STATS["policy_refusals"] += 1
                if pi >= len(policy_waits):
                    raise
                ra = getattr(e, "retry_after", None)
                try:
                    w = max(float(ra), 5.0) if ra else policy_waits[pi]
                except Exception:
                    w = policy_waits[pi]
                log(policy_refusal=label, wait_s=w, retry_after=ra, err=str(e)[:600])
                pi += 1
                time.sleep(w)
            else:
                if "timeout" in msg.lower():
                    STATS["timeouts"] += 1
                else:
                    STATS["other_errors"] += 1
                if oi >= len(other_waits):
                    raise
                log(retry=label, wait_s=other_waits[oi], err=msg[:200])
                time.sleep(other_waits[oi])
                oi += 1


def q(st, block, item, params):
    return call(lambda: st.at(block).query(item, params), f"{getattr(item, 'name', item)}@{block}")


def qb(st, block, item, param_sets):
    return call(lambda: st.at(block).query_batch(item, param_sets), f"batch {getattr(item, 'name', item)}@{block}")


def last_epoch(st, block, netuid):
    return int(_plain(q(st, block, M.LastMechansimStepBlock, [netuid])) or 0)


def lean_epoch_inputs(st, netuid, E):
    """Copy of s1 payout_bisect.lean_epoch_inputs: inputs of epoch block E with 2 historical runtime calls
    (metagraph + hyperparameters at E-1); weights read at E (commit-reveal reveals land in E's initialization);
    the chain's stored Incentive at E is kept for the exactness check."""
    before = st.at(E - 1)
    m0 = call(lambda: before.subnets.metagraph(netuid=netuid), f"metagraph {netuid}@{E-1}")
    hp = call(lambda: before.subnets.subnet_hyperparameters(netuid=netuid), f"hparams {netuid}@{E-1}") or {}
    weights = call(lambda: st.at(E).weights.weights(netuid=netuid), f"weights {netuid}@{E}")
    inc = _vec(q(st, E, M.Incentive, [netuid]))
    owner_hk = str(_plain(q(st, E - 1, M.SubnetOwnerHotkey, [netuid])) or "")
    n = len(m0.neurons)
    owner_uid = next((int(x.uid) for x in m0.neurons if str(x.hotkey) == owner_hk), -1)
    kappa = hp.get("kappa", 32767)
    kappa = kappa / 65535 if kappa > 1 else float(kappa)
    return EpochInputs(
        netuid=netuid, block=E, n=n, kappa=kappa, activity_cutoff=activity_cutoff(hp),
        stake=[_amount(x.total_stake) for x in m0.neurons],
        validator_permit=[bool(x.validator_permit) for x in m0.neurons],
        last_update=[int(x.last_update) for x in m0.neurons],
        block_at_registration=[int(x.block_at_registration) for x in m0.neurons],
        weights={int(v): {int(u): float(w) for u, w in row.items()} for v, row in weights.items()},
        chain_incentive=[a / U16 for a in inc][:n], owner_uid=owner_uid,
        meta={"tempo": int(hp.get("tempo") or 0), "yuma_version": hp.get("yuma_version"),
              "epoch_consensus": hp.get("epoch_consensus"), "commit_reveal": bool(hp.get("commit_reveal_weights_enabled")),
              "hotkeys": [str(x.hotkey) for x in m0.neurons], "chain_incentive_u16": inc,
              "hyperparameters": {k: (v if isinstance(v, (int, float, str, bool, type(None))) else str(v)) for k, v in hp.items()}})
