"""yuma diff: what a subtensor code change does to real subnet payouts, before it ships.

Both refs' epoch runners (pallet-subtensor's own test binary with native/harness/replay_harness.rs, see
native/BUILD.md) replay the same recorded real finney epochs: raw storage read from an archive node at the block
before each epoch. Per subnet it reports the UIDs whose incentive, dividends or payout changed, the largest and the
total change in rao, how much alpha moved between miners and validators, and whether each ref reproduces what the
chain stored at that epoch. Output: terminal text, a paste-ready markdown summary (job summary / PR comment body)
and JSON.

  yuma diff --base v501 --head v502                      # default sample of subnets, latest epoch each
  yuma diff --base v479 --head v501 --at 30:9695237 --at 62:9695205
  yuma diff --base-runner a/replay-runner --head-runner b/replay-runner --inputs pack/ --md out.md --json out.json
  yuma diff --fetch-only --subnets default --epochs 2   # fill the epoch cache (what the Action caches)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from . import native

# A spread of live subnets: commit-reveal (1 4 8 11), Yuma3 (7 12 82), liquid alpha with Yuma3 (2 15 96 117), several
# mechanisms (12 44 70), owner-set validator/miner splits that are not equal (7 20 41 73 122 as of Dec 2026; 16 35 47
# 70 also had one in Oct 2026), and plain Yuma2 without commit-reveal (9 19 30 50 62). The report labels each subnet
# from the flags and split stored at its own epoch, not from this list.
DEFAULT_SUBNETS = (1, 2, 4, 7, 8, 9, 11, 12, 15, 16, 19, 20, 30, 35, 41, 44, 47, 50, 62, 70, 73, 82, 96, 117, 122)
CACHE = Path(os.environ.get("YUMA_DIFF_CACHE", Path.home() / ".cache" / "yuma-diff"))
RAO = 10 ** 9
BT = chr(96)


def log(msg: str) -> None:
    print(f"[yuma diff] {msg}", file=sys.stderr, flush=True)


def code(s) -> str:
    return f"{BT}{s}{BT}"


# ------------------------------------------------------------------------------------------------ epoch inputs
def prev_epoch_block(d: dict) -> int | None:
    """The subnet's previous epoch block: LastMechansimStepBlock as it stood at E-1."""
    try:
        v = d["kv"].get(native.storage_key(d, "LastMechansimStepBlock", (d["netuid"],)))
    except KeyError:
        return None
    b = int.from_bytes(bytes.fromhex(v), "little") if v else None
    return b if b and b < d["epoch_block"] else None


def _read_at(d: dict) -> float:
    try:
        import calendar
        return calendar.timegm(time.strptime(d["read_at"], "%Y-%m-%dT%H:%M:%SZ"))
    except Exception:
        return 0.0


def scan_dumps(dirs) -> dict[tuple[int, int], Path]:
    """(netuid, epoch block) -> dump file, from NETUID_BLOCK.json.gz names in the given directories."""
    out = {}
    for d in dirs:
        d = Path(d)
        if not d.is_dir(): continue
        for p in d.glob("*.json.gz"):
            a, _, b = p.name[:-8].partition("_")
            if a.isdigit() and b.isdigit():
                out.setdefault((int(a), int(b)), p)
    return out


def dump_cached(netuid: int, block: int | None, cache: Path, url: str, dirs=(), offline: bool = False) -> tuple[dict, Path, bool]:
    """One epoch's dump: from a pack / the cache when present, else read from the archive (and cached)."""
    if block is not None:
        hit = scan_dumps([*dirs, cache]).get((netuid, block))
        if hit: return native.load(hit), hit, False
    if offline:
        raise SystemExit(f"SN{netuid} epoch {block}: not recorded in {[str(x) for x in dirs] + [str(cache)]} (offline)")
    t0 = time.time()
    d = native.dump(netuid, block, url, log=lambda m: log(f"sn{netuid}: {m}"))
    cache.mkdir(parents=True, exist_ok=True)
    p = native.save(d, cache / f"{netuid}_{d['epoch_block']}.json.gz")
    log(f"sn{netuid}: read epoch {d['epoch_block']} (spec {d['spec_E-1']}) from the archive in {time.time() - t0:.0f} s, {d['rpc_calls']} calls")
    return d, p, True


def select_epochs(subnets, epochs: int, at, dirs, cache: Path, url: str, max_age_h: float, offline: bool):
    """[(dump, path)]: the pinned --at epochs, else for each subnet its newest epochs (from the packs / cache when
    read within max_age_h hours, else the latest from the archive and the ones before it)."""
    sel, fetched = [], 0
    if at:
        for n, b in at:
            d, p, f = dump_cached(n, b, cache, url, dirs, offline); sel.append((d, p)); fetched += f
        return sel, fetched
    have = scan_dumps([*dirs, cache])
    for n in subnets:
        mine = sorted(((b, p) for (m, b), p in have.items() if m == n), reverse=True)
        fresh = []
        for b, p in mine:
            d = native.load(p)
            if offline or max_age_h <= 0 or time.time() - _read_at(d) <= max_age_h * 3600:
                fresh.append((d, p))
            if len(fresh) >= epochs: break
        if len(fresh) < epochs and not offline:
            fresh = []
            try:
                d, p, f = dump_cached(n, None, cache, url, dirs); fetched += f; fresh.append((d, p))
                while len(fresh) < epochs:
                    pb = prev_epoch_block(fresh[-1][0])
                    if not pb: break
                    d, p, f = dump_cached(n, pb, cache, url, dirs); fetched += f; fresh.append((d, p))
            except Exception as ex:  # one unreadable subnet must not sink the whole diff
                log(f"sn{n}: archive read failed ({str(ex)[:200]}) - skipped")
        if not fresh:
            log(f"sn{n}: no recorded epoch - skipped")
        sel += fresh[:epochs]
    return sel, fetched


# ------------------------------------------------------------------------------------------------------ runners
def runner_info(exe: Path) -> dict:
    info = {"path": str(exe)}
    f = exe.parent / "info.txt"
    if f.exists():
        for line in f.read_text().splitlines():
            k, _, v = line.partition(" ")
            if k in ("tag", "ref", "commit", "spec_version", "sha256", "build_seconds", "rustc"): info[k] = v
    if "sha256" not in info:
        info["sha256"] = hashlib.sha256(exe.read_bytes()).hexdigest()
    return info


def resolve_runner(ref: str | None, runner: str | None, runner_url: str | None, build: bool,
                   subtensor: str | None, cache: Path) -> Path:
    """Explicit --*-runner path; a prebuilt runner for the ref ($YUMA_NATIVE_BIN_DIR/<ref>, the cache, or
    --runner-url with {ref}); else build it (--build) from a subtensor clone."""
    if runner:
        p = Path(runner)
        if not p.is_file(): raise SystemExit(f"runner {p} not found")
        return p
    if not ref: raise SystemExit("give --base/--head refs or --base-runner/--head-runner")
    for c in (native.BIN_DIR / ref / "replay-runner", cache / "bin" / ref / "replay-runner"):
        if c.is_file(): return c
    dst = cache / "bin" / ref / "replay-runner"
    if runner_url:
        url = runner_url.format(ref=ref)
        log(f"downloading the {ref} runner from {url}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(url, timeout=120) as r, open(dst, "wb") as f: shutil.copyfileobj(r, f)
        dst.chmod(0o755)
        return dst
    if build:
        script = Path(os.environ.get("YUMA_BUILD_SCRIPT", native.REPO / "scripts" / "diff_build_runner.sh"))
        src = Path(subtensor) if subtensor else cache / "subtensor"
        if not (src / ".git").exists():
            subprocess.run(["git", "clone", "-q", "--filter=blob:none", "https://github.com/opentensor/subtensor.git", str(src)], check=True)
        env = dict(os.environ, CARGO_TARGET_DIR=os.environ.get("CARGO_TARGET_DIR", str(cache / "target")))
        log(f"building the {ref} runner (about 8 min cold, less with a warm CARGO_TARGET_DIR)")
        subprocess.run(["bash", str(script), str(src), ref, str(dst.parent)], check=True, env=env)
        return dst
    raise SystemExit(f"no runner for {ref}: not in {native.BIN_DIR} or {cache / 'bin'}; pass --runner-url or --build "
                     "(builds subtensor's pallet test binary, see native/BUILD.md)")


# --------------------------------------------------------------------------------------------------------- diff
def _budget_ov(d: dict, delta: int) -> list[str] | None:
    if not delta: return None
    b = d["budgets"]
    return [f"budgets {b['miner']} {max(0, b['local'] + delta)} {b['root']}"]


def replay_pair(d: dict, base: Path, head: Path) -> tuple[dict, dict, dict]:
    """Run both refs on one epoch with identical inputs. The split of the dividend budget between local and root
    is not stored on chain; native.run_pinned finds it (to a few rao) from whichever ref reproduces the chain's
    stored Emission, and the other ref then runs with that same budget."""
    b = native.run_pinned(d, "base", binary=base)
    cb = native.compare(d, b)
    delta = b["budget_delta_rao"]
    if cb["byte_exact"]:
        h = native.run(d, "head", _budget_ov(d, delta), binary=head)
    else:
        h = native.run_pinned(d, "head", binary=head)
        delta = h["budget_delta_rao"]
        if delta and native.compare(d, h)["byte_exact"]:
            b = native.run(d, "base", _budget_ov(d, delta), binary=base); cb = native.compare(d, b)
        elif delta:  # head did not match either: run both on the budgets as dumped
            h = native.run(d, "head", None, binary=head); delta = 0
    return b, h, {"base": cb, "head": native.compare(d, h), "budget_delta_rao": delta}


def _vec(o: dict, nm: str) -> list[int]:
    return native.vec(o["out"].get(nm) or "", native.WIDTH[nm.split("[")[0]]) or []


def _split(d: dict) -> list[int] | None:
    """SubnetEmissionWeights (owner-set split: burn, recycle, owner, validator, miner; u64 fractions of 2^64), if any."""
    if "SubnetEmissionWeights" not in d["items"]: return None
    try:
        v = d["kv"].get(native.storage_key(d, "SubnetEmissionWeights", (d["netuid"],)))
    except Exception:
        return None
    if not v: return None
    try:
        x = native.vec(v, 8)  # Vec of 5 fixed-point u64 fractions (sum = 2^64)
    except Exception:
        return None
    return x if x and len(x) == 5 else None


def kind(d: dict) -> str:
    f = d["flags"]; k = []
    if f.get("commit_reveal"): k.append("CR")
    k.append("Yuma3" if f.get("yuma3") else "Yuma2")
    if f.get("liquid_alpha"): k.append("LA")
    if f.get("mech_count", 1) > 1: k.append(f"{f['mech_count']} mech")
    s = _split(d)
    if s and sum(s[2:]):
        o, v, m = (x * 100 / sum(s) for x in s[2:])
        if abs(v - m) > 0.5: k.append(f"split {o:.3g}/{v:.3g}/{m:.3g}")
    return " ".join(k)


def diff_epoch(d: dict, base: Path, head: Path) -> dict:
    b, h, cmp = replay_pair(d, base, head)
    hot = d["hotkeys"]; n = len(hot)
    hk_uid = {hk: u for u, hk in enumerate(hot) if hk}
    inc_names = sorted(k for k in set(b["out"]) | set(h["out"]) if k.startswith("Incentive["))
    vb = {nm: _vec(b, nm) for nm in b["out"]}; vh = {nm: _vec(h, nm) for nm in h["out"]}
    at = lambda v, i: v[i] if i < len(v) else None
    inc_ch = {u for nm in inc_names for u in range(n) if at(vb.get(nm, []), u) != at(vh.get(nm, []), u)}
    div_ch = {u for u in range(n) if at(vb.get("Dividends", []), u) != at(vh.get("Dividends", []), u)}
    other = {}
    for nm in sorted(set(vb) | set(vh)):
        if nm.startswith("Incentive[") or nm == "Dividends": continue
        x, y = vb.get(nm, []), vh.get(nm, [])
        k = sum(1 for i in range(max(len(x), len(y))) if at(x, i) != at(y, i))
        if k: other[nm] = k
    for nm in sorted(set(b["outp"]) | set(h["outp"])):
        mb, mh = b["outp"].get(nm, {}), h["outp"].get(nm, {})
        k = sum(1 for kk in set(mb) | set(mh) if mb.get(kk) != mh.get(kk))
        if k: other[nm + " rows"] = k
    hks = set(b["emit"]) | set(h["emit"])
    pay_ch, extra = set(), 0
    for hk in hks:
        if b["emit"].get(hk, (0, 0)) == h["emit"].get(hk, (0, 0)): continue
        if hk in hk_uid: pay_ch.add(hk_uid[hk])
        else: extra += 1
    changed = sorted(inc_ch | div_ch | pay_ch)
    em = lambda o, u: o["emit"].get(hot[u], (0, 0)) if hot[u] else (0, 0)
    rows = []
    for u in changed:
        (sb, vb_), (sh, vh_) = em(b, u), em(h, u)
        rows.append({"uid": u, "hotkey": hot[u],
                     "incentive": [[at(vb.get(nm, []), u), at(vh.get(nm, []), u)] for nm in inc_names],
                     "dividends": [at(vb.get("Dividends", []), u), at(vh.get("Dividends", []), u)],
                     "miner_rao": [sb, sh], "validator_rao": [vb_, vh_], "delta_rao": (sh - sb) + (vh_ - vb_)})
    rows.sort(key=lambda r: (-abs(r["delta_rao"]), r["uid"]))
    ds = sum(h["emit"].get(k, (0, 0))[0] - b["emit"].get(k, (0, 0))[0] for k in hks)
    dv = sum(h["emit"].get(k, (0, 0))[1] - b["emit"].get(k, (0, 0))[1] for k in hks)
    top = rows[0] if rows and rows[0]["delta_rao"] else None
    tot = lambda o, i: sum(x[i] for x in o["emit"].values())
    return {
        "netuid": d["netuid"], "epoch_block": d["epoch_block"], "spec_at_epoch": d["spec_E-1"], "n": n,
        "kind": kind(d), "flags": d["flags"], "split": _split(d),
        "funded_rao": {"miner": d["budgets"]["miner"], "validator": d["budgets"]["local"], "root": d["budgets"]["root"]},
        "base_matches_chain": cmp["base"]["byte_exact"], "head_matches_chain": cmp["head"]["byte_exact"],
        "budget_pin_rao": cmp["budget_delta_rao"],
        "uids_changed": len(changed), "incentive_changed": len(inc_ch), "dividends_changed": len(div_ch),
        "payout_changed": len(pay_ch), "max_uid_change_rao": top["delta_rao"] if top else 0,
        "max_uid": top["uid"] if top else None, "total_change_rao": ds + dv, "miners_change_rao": ds,
        "validators_change_rao": dv, "paid_rao": {"base": {"miners": tot(b, 0), "validators": tot(b, 1)},
                                                  "head": {"miners": tot(h, 0), "validators": tot(h, 1)}},
        "other_outputs_changed": other, "non_uid_hotkeys_changed": extra,
        "epoch_ms": {"base": b["epoch_ms"], "head": h["epoch_ms"]}, "uids": rows,
    }


def summarize(results: list[dict]) -> dict:
    by = {}
    for r in results: by.setdefault(r["netuid"], []).append(r)
    subnets = []
    for n, rs in sorted(by.items()):
        mx = max(rs, key=lambda r: abs(r["max_uid_change_rao"]))
        subnets.append({"netuid": n, "kind": rs[0]["kind"], "n": rs[0]["n"], "epochs": [r["epoch_block"] for r in rs],
                        "uids_changed": len({u["uid"] for r in rs for u in r["uids"]}),
                        "max_uid_change_rao": mx["max_uid_change_rao"], "max_uid": mx["max_uid"],
                        "total_change_rao": sum(r["total_change_rao"] for r in rs),
                        "miners_change_rao": sum(r["miners_change_rao"] for r in rs),
                        "validators_change_rao": sum(r["validators_change_rao"] for r in rs),
                        "base_matches_chain": sum(r["base_matches_chain"] for r in rs),
                        "head_matches_chain": sum(r["head_matches_chain"] for r in rs)})
    return {"subnets": len(subnets), "subnets_changed": sum(1 for s in subnets if s["uids_changed"]),
            "epochs": len(results), "uids_replayed": sum(r["n"] for r in results),
            "uid_epochs_changed": sum(r["uids_changed"] for r in results),
            "max_uid_change_rao": max((r["max_uid_change_rao"] for r in results), key=abs, default=0),
            "total_change_rao": sum(r["total_change_rao"] for r in results),
            "miners_change_rao": sum(r["miners_change_rao"] for r in results),
            "validators_change_rao": sum(r["validators_change_rao"] for r in results),
            "base_matches_chain": sum(r["base_matches_chain"] for r in results),
            "head_matches_chain": sum(r["head_matches_chain"] for r in results), "per_subnet": subnets}


# ------------------------------------------------------------------------------------------------------ output
def rao(x: int) -> str:
    return f"{x:+,}" if x else "0"


def alpha(x: int) -> str:
    s = f"{abs(x) / RAO:,.9f}".rstrip("0").rstrip(".")
    return ("-" if x < 0 else "+" if x > 0 else "") + s + " alpha"


def to_markdown(rep: dict, top: int = 10) -> str:
    s, b, h = rep["summary"], rep["base"], rep["head"]
    bn, hn = code(b["label"]), code(h["label"])
    L = [f"### yuma diff: {bn} → {hn} on {s['epochs']} real finney epoch{'s' * (s['epochs'] != 1)} ({s['subnets']} subnets)", ""]
    if not s["uid_epochs_changed"]:
        L.append(f"**No UID's incentive, dividends or payout changes** on any of the {s['subnets']} subnets "
                 f"({s['uids_replayed']:,} UID-epochs replayed).")
    else:
        L.append(f"**{s['uid_epochs_changed']:,} of {s['uids_replayed']:,} UID-epochs change** on {s['subnets_changed']} of "
                 f"{s['subnets']} subnets. Largest per-UID change in one epoch: **{rao(s['max_uid_change_rao'])} rao** "
                 f"({alpha(s['max_uid_change_rao'])}). Net: **{rao(s['total_change_rao'])} rao** ({alpha(s['total_change_rao'])}); "
                 f"miners {rao(s['miners_change_rao'])} rao, validators {rao(s['validators_change_rao'])} rao.")
    L += ["", f"Fidelity: {bn} reproduces what the chain stored on {s['base_matches_chain']}/{s['epochs']} epochs, "
              f"{hn} on {s['head_matches_chain']}/{s['epochs']} (every stored output vector byte for byte and every miner "
              "payout to the rao; only the runtime that actually ran an epoch is expected to match it)."]
    L += ["", "| Subnet | Kind | Epochs | UIDs changed | Max per-UID (rao) | Miners (rao) | Validators (rao) | Net (rao) | Chain match base / head |",
          "|---|---|---|---|---|---|---|---|---|"]
    for p in s["per_subnet"]:
        mx = f"{rao(p['max_uid_change_rao'])} (UID {p['max_uid']})" if p["max_uid_change_rao"] else "0"
        ne = len(p["epochs"])
        L.append(f"| SN{p['netuid']} | {p['kind']} | {ne} | {p['uids_changed']}/{p['n']} | {mx} | "
                 f"{rao(p['miners_change_rao'])} | {rao(p['validators_change_rao'])} | {rao(p['total_change_rao'])} | "
                 f"{p['base_matches_chain']}/{ne} / {p['head_matches_chain']}/{ne} |")
    rows = sorted(((r, u) for r in rep["epochs"] for u in r["uids"]), key=lambda x: -abs(x[1]["delta_rao"]))[:top]
    if rows:
        L += ["", f"<details><summary>Largest per-UID changes (top {len(rows)})</summary>", "",
              "| Subnet | Epoch | UID | Incentive (u16) | Dividends (u16) | Miner payout (rao) | Validator payout (rao) | Change (rao) |",
              "|---|---|---|---|---|---|---|---|"]
        for r, u in rows:
            inc = ", ".join(f"{x}→{y}" if x != y else f"{x}" for x, y in u["incentive"])
            dv = f"{u['dividends'][0]}→{u['dividends'][1]}" if u["dividends"][0] != u["dividends"][1] else f"{u['dividends'][0]}"
            L.append(f"| SN{r['netuid']} | {r['epoch_block']:,} | {u['uid']} | {inc} | {dv} | {u['miner_rao'][0]:,} → {u['miner_rao'][1]:,} | "
                     f"{u['validator_rao'][0]:,} → {u['validator_rao'][1]:,} | {rao(u['delta_rao'])} |")
        L += ["", "</details>"]
    if len(rep["epochs"]) > s["subnets"]:
        L += ["", "<details><summary>Per epoch</summary>", "",
              "| Subnet | Epoch | Spec | UIDs changed | Miner budget (rao) | Miners paid base → head (rao) | Net (rao) |", "|---|---|---|---|---|---|---|"]
        for r in rep["epochs"]:
            L.append(f"| SN{r['netuid']} | {r['epoch_block']:,} | {r['spec_at_epoch']} | {r['uids_changed']}/{r['n']} | "
                     f"{r['funded_rao']['miner']:,} | {r['paid_rao']['base']['miners']:,} → {r['paid_rao']['head']['miners']:,} | "
                     f"{rao(r['total_change_rao'])} |")
        L += ["", "</details>"]
    oth = sorted({k for r in rep["epochs"] for k in r["other_outputs_changed"]})
    if oth: L += ["", "Other stored outputs that change: " + ", ".join(code(k) for k in oth) + "."]
    ref = lambda i: f"{code(i['label'])} " + (f"{i['commit'][:12]} " if i.get("commit") else "") + f"(spec {i.get('spec_version', '?')})"
    L += ["", f"Runners: {ref(b)}, {ref(h)}: pallet-subtensor's own test binary at each ref, running "
              f"{code('epoch_with_mechanism_budgets')} on raw finney storage read at the block before each epoch. Epochs: "
              + ", ".join(f"SN{r['netuid']}@{r['epoch_block']}" for r in rep["epochs"][:30])
              + (" …" if len(rep["epochs"]) > 30 else "") + ".", ""]
    return "\n".join(L)


def to_terminal(rep: dict) -> str:
    s = rep["summary"]
    out = [f"yuma diff {rep['base']['label']} -> {rep['head']['label']}: {s['epochs']} epochs on {s['subnets']} subnets, "
           f"{s['uid_epochs_changed']}/{s['uids_replayed']} UID-epochs changed, max {rao(s['max_uid_change_rao'])} rao, "
           f"net {rao(s['total_change_rao'])} rao (miners {rao(s['miners_change_rao'])}, validators {rao(s['validators_change_rao'])}); "
           f"chain match: base {s['base_matches_chain']}/{s['epochs']}, head {s['head_matches_chain']}/{s['epochs']}"]
    for p in s["per_subnet"]:
        out.append(f"  SN{p['netuid']:<4} {p['kind']:<26} {len(p['epochs'])} ep  changed {p['uids_changed']:>4}/{p['n']:<4} "
                   f"max {rao(p['max_uid_change_rao']):>16}  miners {rao(p['miners_change_rao']):>18}  "
                   f"validators {rao(p['validators_change_rao']):>14}  net {rao(p['total_change_rao']):>18}")
    return "\n".join(out)


# --------------------------------------------------------------------------------------------------------- CLI
def _subnets(s: str) -> list[int]:
    out = []
    for part in (s or "default").replace(",", " ").split():
        if part == "default": out += DEFAULT_SUBNETS
        elif "-" in part: x, y = part.split("-"); out += range(int(x), int(y) + 1)
        else: out.append(int(part))
    return list(dict.fromkeys(out))


def _at(s: str) -> tuple[int, int]:
    x, _, y = s.partition(":")
    return int(x), int(y.replace(",", "").replace("_", ""))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="yuma diff", description="What a subtensor change does to real subnet payouts: "
                                 "replay the same real finney epochs with the epoch code of two refs and diff every UID.")
    ap.add_argument("--base", help="subtensor ref of the code before the change (tag, branch or commit)")
    ap.add_argument("--head", help="subtensor ref of the code after the change")
    ap.add_argument("--base-runner", help="prebuilt runner binary for base (skips lookup / build)")
    ap.add_argument("--head-runner", help="prebuilt runner binary for head")
    ap.add_argument("--runner-url", help="download a missing prebuilt runner from this URL template ({ref} is replaced)")
    ap.add_argument("--build", action="store_true", help="build a missing runner (cargo, about 8 min cold)")
    ap.add_argument("--subtensor", help="subtensor clone to build from (default: a clone in the cache)")
    ap.add_argument("--subnets", default="default", help="'default' (25 subnets), or a list like 1,30,62 or 1-10")
    ap.add_argument("--epochs", type=int, default=1, help="latest N epochs per subnet (default 1)")
    ap.add_argument("--at", action="append", type=_at, default=[], metavar="SN:BLOCK", help="exact epoch(s) instead")
    ap.add_argument("--inputs", action="append", default=[], help="directory of recorded epochs (NETUID_BLOCK.json.gz)")
    ap.add_argument("--cache", default=str(CACHE), help=f"cache directory (default {CACHE}, env YUMA_DIFF_CACHE)")
    ap.add_argument("--max-age-hours", type=float, default=48, help="reuse recorded latest epochs this recent (0: any age)")
    ap.add_argument("--offline", action="store_true", help="never read the archive; use recorded epochs only")
    ap.add_argument("--url", default=native.ARCHIVE, help="archive node (default: the public finney archive)")
    ap.add_argument("--fetch-only", action="store_true", help="only record the epochs into the cache, no diff")
    ap.add_argument("--md", help="write the markdown summary here (job summary / PR comment body)")
    ap.add_argument("--json", dest="json_out", help="write the JSON report here")
    ap.add_argument("--base-label", help="name for base in the report (default: the ref)")
    ap.add_argument("--head-label", help="name for head in the report")
    ap.add_argument("--fail-on-change", action="store_true", help="exit 1 when any UID's pay changes")
    a = ap.parse_args(argv)
    cache = Path(a.cache) / "epochs"
    t0 = time.time()
    sel, fetched = select_epochs(_subnets(a.subnets), a.epochs, a.at, a.inputs, cache, a.url, a.max_age_hours, a.offline)
    log(f"{len(sel)} epochs ready ({fetched} read from the archive) in {time.time() - t0:.0f} s")
    if a.fetch_only:
        print(json.dumps({"epochs": [str(p) for _, p in sel], "fetched": fetched}))
        return 0
    if not sel: raise SystemExit("no epochs to replay")
    base = resolve_runner(a.base, a.base_runner, a.runner_url, a.build, a.subtensor, Path(a.cache))
    head = resolve_runner(a.head, a.head_runner, a.runner_url, a.build, a.subtensor, Path(a.cache))
    bi, hi = runner_info(base), runner_info(head)
    bi["label"] = a.base_label or a.base or bi.get("tag") or bi.get("ref") or "base"
    hi["label"] = a.head_label or a.head or hi.get("tag") or hi.get("ref") or "head"
    t1 = time.time(); results = []
    for d, p in sel:
        r = diff_epoch(d, base, head); r["input"] = p.name; results.append(r)
        log(f"SN{r['netuid']} @{r['epoch_block']}: {r['uids_changed']}/{r['n']} UIDs changed, max {rao(r['max_uid_change_rao'])} rao, "
            f"chain match base {r['base_matches_chain']} head {r['head_matches_chain']}")
    rep = {"tool": "yuma diff", "version": 1, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "base": bi, "head": hi, "archive": a.url, "fetched_from_archive": fetched,
           "replay_seconds": round(time.time() - t1, 2), "summary": summarize(results), "epochs": results}
    if a.md: Path(a.md).write_text(to_markdown(rep))
    if a.json_out: Path(a.json_out).write_text(json.dumps(rep, indent=1))
    print(to_terminal(rep))
    return 1 if a.fail_on_change and rep["summary"]["uid_epochs_changed"] else 0


if __name__ == "__main__":
    sys.exit(main())
