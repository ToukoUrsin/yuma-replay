"""Merge index shards (build_index.py) into the files the hosted page bundles, and list real pay drops.

Output (in --out, default data/index):
  pay.npz     per subnet: b<N> epoch blocks (int64), i<N> stored Incentive per epoch (uint16, epochs x 256, zero padded),
              l<N> vector length per epoch, x<N> last sampled block (coverage end)
  meta.json   head facts (tempo, owner, mechanisms, consensus, commit-reveal, hotkeys, registration blocks), coverage,
              read counts, and drops[]

A drop (same rule as scripts/baseline/scan.py): a UID's stored Incentive fell by more than 30% between two consecutive
epochs of its subnet, Incentive before >= 1000/65535, on a single-mechanism Yuma subnet, not the owner's UID, and the
UID's current holder registered before the earlier epoch (so it is the same hotkey at both epochs)."""
from __future__ import annotations

import argparse, glob, gzip, json, time
from pathlib import Path

import numpy as np


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("shards", nargs="+")
    ap.add_argument("--head", required=True)
    ap.add_argument("--out", default="data/index")
    ap.add_argument("--min-u16", type=int, default=1000)
    ap.add_argument("--drop", type=float, default=0.30)
    a = ap.parse_args()
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    head = json.load(gzip.open(a.head))
    per: dict[int, dict[int, list[int]]] = {}
    last_x: dict[int, int] = {}
    reads, t_s, errors, xs = 0, 0.0, 0, []
    for f in sorted(sum((glob.glob(s) for s in a.shards), [])):
        d = json.load(gzip.open(f))
        reads += d["stats"]["requests"]; t_s += d["t_s"]
        for p in d["points"]:
            if "error" in p:
                errors += 1; continue
            xs.append(p["X"])
            for n, (l, inc) in p["s"].items():
                n = int(n)
                per.setdefault(n, {})[l] = inc        # same epoch seen at several points: identical stored vector
                last_x[n] = max(last_x.get(n, 0), p["X"])
    tempo = {int(k): int(v or 0) for k, v in head["tempo"].items()}
    arrays, coverage, drops = {}, {}, []
    owner = {int(k): v for k, v in head["owner_hotkey"].items()}
    mech = {int(k): int(v or 1) for k, v in head["mechanisms"].items()}
    cons = {int(k): str(v) for k, v in head["consensus"].items()}
    cr = {int(k): bool(v) for k, v in head["commit_reveal"].items()}
    hks = {int(k): v for k, v in head["hotkeys"].items()}
    reg = {int(k): v for k, v in head["reg"].items()}
    for n, eps in sorted(per.items()):
        bl = sorted(eps)
        m = np.zeros((len(bl), 256), dtype=np.uint16)
        ln = np.zeros(len(bl), dtype=np.int16)
        for i, b in enumerate(bl):
            v = eps[b][:256]
            m[i, :len(v)] = v; ln[i] = len(v)
        arrays[f"b{n}"] = np.array(bl, dtype=np.int64); arrays[f"i{n}"] = m; arrays[f"l{n}"] = ln
        arrays[f"x{n}"] = np.array([last_x[n]], dtype=np.int64)
        t = tempo.get(n, 360)
        gaps = [[bl[i], bl[i + 1]] for i in range(len(bl) - 1) if bl[i + 1] - bl[i] > t + 1]
        coverage[n] = {"epochs": len(bl), "first": bl[0], "last": bl[-1], "seen_until": last_x[n], "tempo": t, "gaps": len(gaps)}
        eligible = mech.get(n, 1) == 1 and cons.get(n, "Yuma") in ("Yuma", "0")
        for i in range(len(bl) - 1):
            e1, e2 = bl[i], bl[i + 1]
            if e2 - e1 > t + 1:
                continue
            a1, a2 = m[i].astype(int), m[i + 1].astype(int)
            k = int(min(ln[i], ln[i + 1]))
            for u in np.nonzero((a1[:k] >= a.min_u16) & (a2[:k] <= (1 - a.drop) * a1[:k]))[0]:
                u = int(u)
                hk = hks.get(n, [])[u] if u < len(hks.get(n, [])) else ""
                r = reg.get(n, [])[u] if u < len(reg.get(n, [])) else 0
                if not eligible or not hk or hk == owner.get(n) or not (0 < r <= e1):
                    continue
                drops.append({"netuid": n, "uid": u, "E1": e1, "E2": e2, "u16_E1": int(a1[u]), "u16_E2": int(a2[u]),
                              "rel_drop": round(1 - a2[u] / a1[u], 4), "hotkey": hk, "commit_reveal": cr.get(n, False)})
    drops.sort(key=lambda d: (-d["E2"], -(d["u16_E1"] - d["u16_E2"])))
    np.savez_compressed(out / "pay.npz", **arrays)
    meta = {"head": head["head"], "generated_at": int(time.time()), "first_point": min(xs), "last_point": max(xs), "points": len(set(xs)), "point_errors": errors,
            "archive_requests": reads + head["stats"]["requests"], "scan_seconds": round(t_s + head["t_s"], 1),
            "subnets": len(per), "coverage": coverage, "tempo": tempo, "owner_hotkey": owner, "mechanisms": mech,
            "consensus": cons, "commit_reveal": cr, "hotkeys": hks, "reg": reg,
            "rule": "Incentive fell >30% between consecutive epochs, from >=1000/65535, single-mechanism Yuma subnet, not the owner UID, same holder since before E1",
            "drops": drops}
    (out / "meta.json").write_text(json.dumps(meta, separators=(",", ":")))
    print(json.dumps({"subnets": len(per), "epochs": sum(c["epochs"] for c in coverage.values()), "drops": len(drops),
                      "points": len(set(xs)), "errors": errors, "requests": meta["archive_requests"],
                      "npz_bytes": (out / "pay.npz").stat().st_size, "meta_bytes": (out / "meta.json").stat().st_size}))


if __name__ == "__main__":
    main()
