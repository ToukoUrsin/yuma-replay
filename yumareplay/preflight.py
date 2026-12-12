"""Pre-flight: what a validator's new weights will do at the subnet's next epoch, before it sends them.

Takes the chain as it stands now (stake, permits, every other validator's current row, bonds), swaps in the new row,
and runs the same Yuma code that matches the chain bit for bit on past epochs (see `yuma replay check`). Reports the
validator's trust after clipping (validator trust), the miners whose weight consensus will clip, its share of the
validator pool and the miners whose incentive moves.

What it cannot see: other validators' weights sent after this read (on commit-reveal subnets, rows still encrypted),
stake moving before the epoch, and new registrations. The backtest in data/preflight_backtest.jsonl measures how much
that costs on real epochs.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass

import numpy as np

from . import bonds as bondmath
from .yuma import EpochInputs, run_epoch

U16 = 65535
RAO = 1e9


def quantise(row: dict[int, float]) -> dict[int, float]:
    """The row as the chain will store it: max-upscaled to u16 (the largest weight becomes 65535), zeros dropped."""
    row = {int(u): float(w) for u, w in row.items() if float(w) > 0}
    if not row:
        return {}
    top = max(row.values())
    q = {u: int(round(w / top * U16)) for u, w in row.items()}
    return {u: float(v) for u, v in q.items() if v > 0}


def parse_row(spec: str) -> dict[int, float] | None:
    """A row from JSON {"uid": w} / [w0, w1, ...] or the plain form "162:0.7,72:0.3"; "current" -> None."""
    import json
    spec = (spec or "").strip()
    if spec in ("", "current"):
        return None
    try:
        raw = json.loads(spec)
    except ValueError:
        try:
            raw = {a.split(":")[0].strip(): a.split(":")[1].strip() for a in spec.split(",") if a.strip()}
        except IndexError:
            raise ValueError('weights must look like 162:0.7,72:0.3 or {"162": 0.7, "72": 0.3}')
    if isinstance(raw, list):
        raw = dict(enumerate(raw))
    if not isinstance(raw, dict):
        raise ValueError('weights must look like 162:0.7,72:0.3 or {"162": 0.7, "72": 0.3}')
    try:
        row = {int(k): float(w) for k, w in raw.items()}
    except (TypeError, ValueError):
        raise ValueError('weights must look like 162:0.7,72:0.3 or {"162": 0.7, "72": 0.3}')
    import math
    bad = [k for k, w in row.items() if not math.isfinite(w) or w < 0]
    if bad:
        raise ValueError(f"weights must be finite numbers of 0 or more; UID {bad[0]} has {row[bad[0]]}")
    return row


def _stale(x: EpochInputs, v: int) -> bool:
    """A permitted, staked validator whose last weights will be past the activity cutoff at this epoch."""
    return bool(x.validator_permit[v]) and float(x.stake[v]) > 0 and int(x.block) - int(x.last_update[v]) > int(x.activity_cutoff)


def _vstanding(x: EpochInputs, b, v: int) -> dict:
    r = run_epoch(x)
    if r.stake[v] <= 0:
        if _stale(x, v):
            raise ValueError(f"UID {v}'s last weights (block {int(x.last_update[v]):,}) will be older than subnet {x.netuid}'s activity cutoff "
                             f"({int(x.activity_cutoff):,} blocks) at the next epoch (block {int(x.block):,}), so the chain will not count it "
                             "as a validator then. Give a new row to check what sending it would do.")
        raise ValueError(f"UID {v} has no active validator stake on subnet {x.netuid} (needs a validator permit and stake).")
    W, Wc = r.W[v], r.Wc[v]
    vt = float(Wc.sum())
    div = None
    if b is not None and len(b.mechanisms) == 1:
        try:
            div = float(bondmath.run_bonds(x, r, b, b.mechanisms[0]).dividends[v])
        except Exception:
            div = None
    return {"r": r, "vtrust": vt, "dividends": div, "W": W, "Wc": Wc}


def _pool(b) -> float | None:
    """Alpha (not rao) one epoch pays validators, from the subnet's last epoch emission."""
    if b is None or not b.chain_emission_rao:
        return None
    R = float(sum(b.chain_emission_rao))
    return R / RAO / 2


def preflight(x: EpochInputs, b, validator: int, new_row: dict[int, float] | None, *,
              min_vtrust: float | None = None, max_drop: float | None = None, max_clipped: float | None = None) -> dict:
    """Run the next epoch with `validator`'s row replaced by `new_row` (None: keep its current row).

    min_vtrust: fail if validator trust after < this. max_drop: fail if it falls by more than this.
    max_clipped: fail if more than this share of the row's weight is clipped away.
    """
    v = int(validator)
    if not 0 <= v < x.n:
        raise ValueError(f"UID {v} is not registered on subnet {x.netuid} (it has UIDs 0-{x.n - 1}).")
    stale_before = new_row is not None and _stale(x, v)
    if stale_before:
        # its weights would be too old to count at the next epoch; compare against its current row sent again now
        x0 = copy.deepcopy(x)
        x0.last_update[v] = max(int(x0.block), int(x0.last_update[v]))
        before = _vstanding(x0, b, v)
    else:
        before = _vstanding(x, b, v)
    y = copy.deepcopy(x)
    if new_row is not None:
        bad = [u for u in new_row if not 0 <= int(u) < x.n]
        if bad:
            raise ValueError(f"The row names UIDs that are not registered on subnet {x.netuid}: {bad[:5]}.")
        q = quantise(new_row)
        if not q:
            raise ValueError("The new row has no positive weight.")
        y.weights[v] = q
        y.last_update[v] = max(int(y.block), int(y.last_update[v]))   # a fresh set: counts as updated for this epoch
    after = _vstanding(y, b, v)
    if new_row is not None and float(after["W"].sum()) <= 0:
        raise ValueError("Nothing in this row would count: the chain drops a validator's weight to itself (except the "
                         "subnet owner's UID) and weights to UIDs registered after the row was set. Give weight to other UIDs.")
    ra, rb = after["r"], before["r"]
    W, Wc = after["W"], after["Wc"]
    lost = W - Wc
    clipped = [{"uid": int(j), "weight": round(float(W[j]), 6), "consensus": round(float(ra.consensus[j]), 6),
                "kept": round(float(Wc[j]), 6), "lost": round(float(lost[j]), 6)}
               for j in np.argsort(-lost) if lost[j] > 1e-9][:12]
    inc0, inc1 = rb.incentive_u16, ra.incentive_u16
    d = inc1.astype(np.int64) - inc0.astype(np.int64)
    movers = [{"uid": int(j), "before": round(float(inc0[j] / U16), 6), "after": round(float(inc1[j] / U16), 6)}
              for j in np.argsort(-np.abs(d)) if d[j] != 0][:10]
    pool = _pool(b)
    out = {
        "netuid": x.netuid, "validator": v, "epoch_block": int(x.block),
        "hotkey": (x.meta.get("hotkeys") or [None] * x.n)[v] if x.meta.get("hotkeys") else None,
        "commit_reveal": bool(x.meta.get("commit_reveal")),
        "stake_share": round(float(ra.stake[v]), 6),
        "vtrust_before": round(before["vtrust"], 6), "vtrust_after": round(after["vtrust"], 6),
        "clipped_share": round(float(lost.sum()), 6), "clipped": clipped,
        "dividends_before": None if before["dividends"] is None else round(before["dividends"], 6),
        "dividends_after": None if after["dividends"] is None else round(after["dividends"], 6),
        "pool_alpha": None if pool is None else round(pool, 4),
        "miners_moved": int((d != 0).sum()), "movers": movers,
        "earning_before": int((inc0 > 0).sum()), "earning_after": int((inc1 > 0).sum()),
        # UIDs in the row that are themselves validators (with active stake), so they are not called miners
        "validator_targets": sorted(int(j) for j in np.nonzero(W > 0)[0] if ra.stake[j] > 0),
    }
    if out["dividends_after"] is not None and pool is not None:
        out["alpha_before"] = round(out["dividends_before"] * pool, 4)
        out["alpha_after"] = round(out["dividends_after"] * pool, 4)
    fails = []
    if min_vtrust is not None and after["vtrust"] < min_vtrust:
        fails.append(f"validator trust {after['vtrust']:.4f} is below {min_vtrust}")
    if max_drop is not None and before["vtrust"] - after["vtrust"] > max_drop:
        fails.append(f"validator trust falls by {before['vtrust'] - after['vtrust']:.4f}, more than {max_drop}")
    if max_clipped is not None and float(lost.sum()) > max_clipped:
        fails.append(f"{float(lost.sum()) * 100:.1f}% of the row is clipped away, more than {max_clipped * 100:.1f}%")
    if stale_before:
        out["before_note"] = (f"Its last weights (block {int(x.last_update[v]):,}) will be past the activity cutoff at the next epoch, "
                              "so 'before' is its current row sent again now.")
    last = (x.meta.get("vtrust_last") or [])
    if v < len(last):
        out["vtrust_last"] = round(float(last[v]), 6)   # what the chain stored at the last epoch, for comparison
    out["pass"], out["fails"] = not fails, fails
    rp = int(x.meta.get("reveal_period") or 1)
    tempo = int(x.meta.get("tempo") or 360)
    if out["commit_reveal"]:
        # a commit is revealed at the first epoch after its drand reveal round: with reveal period N, usually N epochs
        # after the next one, so a row committed now is first used then, not at the next epoch
        out["applies_at_block"] = int(x.block) + rp * (tempo + 1)
        out["caveat"] = (f"Commit-reveal subnet (reveal period {rp}): a row you commit now is revealed and first used about "
                         f"{rp} epoch{'s' if rp != 1 else ''} after the next one, near block {out['applies_at_block']:,}. Pre-flight runs it "
                         "against the rows revealed so far; other validators' newer rows stay encrypted until then.")
    else:
        out["applies_at_block"] = int(x.block)
        out["caveat"] = "Other validators may still change their rows before the epoch."
    # a range the backtest says the stored value usually lands in: between the replay and the last stored value, +-0.01
    # (numbers.json preflight.all.in_range: the share of real changes it held)
    ref = out.get("vtrust_last", out["vtrust_before"])
    out["range"] = [round(max(0.0, min(out["vtrust_after"], ref) - 0.01), 4), round(min(1.0, max(out["vtrust_after"], ref) + 0.01), 4)]
    if b is not None and len(getattr(b, "mechanisms", [])) > 1:
        out["caveat"] += (f" This subnet runs {len(b.mechanisms)} mechanisms: pre-flight replays mechanism 0's weights only, "
                          "and does not show dividends.")
    # the best single number for the trust the chain will store, by the backtest (numbers.json preflight.forecast):
    # the replay, except on commit-reveal subnets, where the row is used an epoch or more later against rows still
    # encrypted now; there the last stored value was closer (scripts/make_numbers.py, forecast rule)
    if out["commit_reveal"] and "vtrust_last" in out:
        out["forecast"], out["forecast_basis"] = out["vtrust_last"], "last_stored"
        if abs(out["vtrust_after"] - out["vtrust_before"]) > 0.01:
            out["forecast_note"] = ("This row moves the replay from {:.4f} to {:.4f}; on commit-reveal subnets the chain uses it an epoch later, "
                                    "against rows that are still encrypted, and in the backtest the stored value stayed nearer last epoch's. "
                                    "The pass/fail check uses the replay.").format(out["vtrust_before"], out["vtrust_after"])
    else:
        out["forecast"], out["forecast_basis"] = out["vtrust_after"], "replay"
    return out


class PreflightBlocked(Exception):
    def __init__(self, report: dict):
        self.report = report
        super().__init__("pre-flight blocked set_weights: " + "; ".join(report["fails"]))


def set_weights_checked(netuid: int, weights: dict[int, float], *, wallet=None, hotkey: str | None = None,
                        network: str | None = None, min_vtrust: float | None = 0.5, max_drop: float | None = None,
                        max_clipped: float | None = None, dry_run: bool = False, validator: int | None = None, **kw):
    """Drop-in for bittensor.set_weights that runs pre-flight first and refuses to send if a threshold fails.

        from yumareplay.preflight import set_weights_checked
        set_weights_checked(1, {0: 0.1, 1: 0.7, 2: 0.2}, wallet="my_coldkey", hotkey="my_hotkey", max_drop=0.05)

    min_vtrust defaults to 0.5: a row that would leave the validator keeping under half of its weight is refused even
    when nothing changed (pass min_vtrust=None to turn that off).
    Returns (report, ExtrinsicResult or None when dry_run). Raises PreflightBlocked with the report attached.
    """
    import bittensor as bt
    from . import chain
    st = chain.connect(network)
    x, b, info = chain.fetch_current_inputs(st, netuid)
    if x is None:
        raise ValueError(f"subnet {netuid} not found")
    if validator is None:
        ss58 = _hotkey_ss58(wallet, hotkey)
        hks = x.meta.get("hotkeys") or []
        if ss58 not in hks:
            raise ValueError(f"hotkey {ss58} is not registered on subnet {netuid}")
        validator = hks.index(ss58)
    rep = preflight(x, bondmath.BondInputs.from_dict(b) if isinstance(b, dict) else b, validator, weights,
                    min_vtrust=min_vtrust, max_drop=max_drop, max_clipped=max_clipped)
    rep["blocks_left"] = info["blocks_left"]
    if not rep["pass"]:
        raise PreflightBlocked(rep)
    if dry_run:
        return rep, None
    kwargs = {"wallet": wallet, "hotkey": hotkey, **kw}
    if network:
        kwargs["network"] = network
    return rep, bt.set_weights(netuid, weights, **kwargs)


def _hotkey_ss58(wallet, hotkey) -> str:
    if hotkey and str(hotkey).startswith("5") and len(str(hotkey)) > 40:
        return str(hotkey)
    import bittensor as bt
    w = wallet if wallet is not None and not isinstance(wallet, str) else bt.Wallet(name=wallet or "default", hotkey=hotkey or "default")
    for attr in ("hotkeypub", "hotkey"):
        try:
            return getattr(w, attr).ss58_address
        except Exception:
            continue
    raise ValueError("could not read the wallet's hotkey address; pass validator=UID or hotkey=SS58")
