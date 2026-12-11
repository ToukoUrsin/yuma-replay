"""Time phase 1 of `yuma why` (the first read) on fresh questions, one after another, each with an empty cache.

    python scripts/first_timing.py pick data/index/meta.json data/whys -n 20 --seed 3 -o cases.json
    python scripts/first_timing.py run cases.json -o timing.jsonl      # on a machine that is not the server

Each question runs `yuma why UID --netuid N --from E1+1 --to E2+5 --first --json` (the user names a block where the
pay was still the old value and one after it fell) in a new process with a new, empty
YUMA_WHY_CACHE, so the time includes starting Python, importing the bittensor SDK, connecting to the public archive,
the identity checks, the bisect over the default 7-day window and the storage reads of the first read. Picks are pay
drops from the index that have no precomputed verdict (data/whys), one per subnet.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def pick(a):
    meta = json.loads(Path(a.meta).read_text())
    have = {p.stem for p in Path(a.whys).glob("*.json")}
    rng = random.Random(a.seed)
    cands = [d for d in meta["drops"] if f"{d['netuid']}_{d['uid']}_{d['E2']}" not in have and d["E1"] >= a.min_e1]
    rng.shuffle(cands)
    seen, out = set(), []
    for d in cands:
        if d["netuid"] in seen:
            continue
        seen.add(d["netuid"])
        out.append({k: d[k] for k in ("netuid", "uid", "E1", "E2")})
        if len(out) >= a.n:
            break
    Path(a.o).write_text(json.dumps(out, indent=1) + "\n")
    print(f"{len(out)} cases -> {a.o}")


def run(a):
    cases = json.loads(Path(a.cases).read_text())
    rows = []
    with open(a.o, "a") as fo:
        for c in cases:
            cache = tempfile.mkdtemp(prefix="yuma-first-")
            env = dict(os.environ, YUMA_WHY_CACHE=cache, YUMA_WHY_QUIET="1")
            cmd = [sys.executable, "-m", "yumareplay.whycli", "why", str(c["uid"]), "--netuid", str(c["netuid"]),
                   "--from", str(c["E1"] + 1), "--to", str(c["E2"] + 5), "--first", "--json"]
            t0 = time.time()
            try:
                p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=a.timeout)
                wall = round(time.time() - t0, 2)
                f = json.loads(p.stdout) if p.returncode == 0 and p.stdout.strip().startswith("{") else None
                err = None if f else (p.stdout + p.stderr)[-400:]
            except subprocess.TimeoutExpired:
                wall, f, err = round(time.time() - t0, 2), None, f"timeout {a.timeout}s"
            row = {"case": f"{c['netuid']}_{c['uid']}_{c['E2']}", "wall_s": wall, "ok": bool(f and f.get("phase") == 1), "error": err}
            if f:
                d = f.get("drop") or {}
                row.update(in_process_s=f.get("elapsed_s"), drop_E2=d.get("E2"), drop_matches_index=d.get("E2") == c["E2"],
                           u16=[d.get("u16_E1"), d.get("u16_E2")] if d else None,
                           candidate=(f.get("candidate") or {}).get("uid"), who_weights=len((f.get("who_weights") or {}).get("weighting", [])),
                           lines=f.get("lines"), unavailable=f.get("unavailable"), timings=f.get("timings"),
                           archive_reads=f.get("archive_reads"))
                if f.get("phase") != 1:  # a registration verdict is final already (no first read needed)
                    row.update(ok=True, final_class=(f.get("verdict") or {}).get("class"))
            rows.append(row)
            fo.write(json.dumps(row) + "\n"); fo.flush()
            print(json.dumps(row), flush=True)
    ok = sorted(r["wall_s"] for r in rows if r["ok"])
    q = lambda p: ok[min(len(ok) - 1, int(round(p * (len(ok) - 1))))] if ok else None
    print(json.dumps({"n": len(rows), "ok": len(ok), "p50_s": q(.5), "p90_s": q(.9), "max_s": ok[-1] if ok else None,
                      "min_s": ok[0] if ok else None, "under_20s": sum(1 for x in ok if x <= 20)}), flush=True)


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("pick"); p.add_argument("meta"); p.add_argument("whys"); p.add_argument("-n", type=int, default=20)
    p.add_argument("--seed", type=int, default=3); p.add_argument("--min-e1", type=int, default=9_640_000); p.add_argument("-o", required=True)
    r = sp.add_parser("run"); r.add_argument("cases"); r.add_argument("-o", required=True); r.add_argument("--timeout", type=int, default=300)
    a = ap.parse_args()
    pick(a) if a.cmd == "pick" else run(a)


if __name__ == "__main__":
    main()
