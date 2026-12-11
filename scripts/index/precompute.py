"""Precompute `yuma why` verdicts for indexed pay drops (bundled into the hosted page so they answer at once).

  python precompute.py drops.json --shard I --nshards K --workers W --out out/whys
Each drop runs exactly as the hosted page runs an epoch link: why(netuid, uid, from=E2-1, to=E2) with the CLI's engine
(native runner when one exists for the runtime). Each worker keeps its own archive cache. Writes <netuid>_<uid>_<E2>.json
and one line per case to <out>/../precompute_<I>.jsonl (wall time, verdict class, engine, match, archive reads)."""
from __future__ import annotations

import argparse, json, os, sys, time, traceback
from multiprocessing import Pool
from pathlib import Path


_ARCH = None


def _arch(cache):
    """One archive (one websocket) per worker process: the public archive limits new connections per source."""
    global _ARCH
    if _ARCH is None:
        from yumareplay.whydata import Archive
        _ARCH = Archive(root=f"{cache}/p{os.getpid()}")
    return _ARCH


def _why(d, cache):
    global _ARCH
    from yumareplay.why import why
    for attempt in range(4):
        try:
            return why(d["netuid"], str(d["uid"]), d["E2"] - 1, d["E2"], "auto", _arch(cache))
        except Exception as e:  # noqa: BLE001
            if attempt == 3 or not any(s in str(e) for s in ("ws_upgrade", "429", "Connection", "closed")):
                raise
            _ARCH = None  # reconnect after the source's 60 s connection window
            time.sleep(65)


def one(args):
    d, out, cache = args
    os.environ["YUMA_WHY_QUIET"] = "1"
    p = Path(out) / f"{d['netuid']}_{d['uid']}_{d['E2']}.json"
    if p.exists():
        return {"case": p.stem, "skipped": True}
    t0 = time.time()
    try:
        r = _why(d, cache)
        r.setdefault("timings", {})["precompute_wall_s"] = round(time.time() - t0, 2)
        p.write_text(json.dumps(r, default=str))
        m = (r.get("match") or {}).get("E2") or {}
        return {"case": p.stem, "s": round(time.time() - t0, 1), "class": (r.get("verdict") or {}).get("class"),
                "engine": (r.get("engine") or {}).get("label"), "exact": m.get("exact"), "uids_equal": m.get("uids_equal"),
                "uids": m.get("uids"), "reads": r.get("archive_reads")}
    except BaseException as e:  # noqa: BLE001
        return {"case": p.stem, "s": round(time.time() - t0, 1), "error": f"{type(e).__name__}: {str(e)[:300]}",
                "tb": traceback.format_exc()[-800:]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("drops")
    ap.add_argument("--shard", type=int, default=0)
    ap.add_argument("--nshards", type=int, default=1)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--out", default="out/whys")
    ap.add_argument("--cache", default="out/cache")
    a = ap.parse_args()
    ds = json.loads(Path(a.drops).read_text())
    mine = ds[a.shard::a.nshards]
    Path(a.out).mkdir(parents=True, exist_ok=True)
    log = Path(a.out).parent / f"precompute_{a.shard}.jsonl"
    jobs = [(d, a.out, a.cache) for d in mine]
    t0 = time.time()
    with Pool(a.workers) as pool, log.open("a") as f:
        for i, r in enumerate(pool.imap_unordered(one, jobs)):
            f.write(json.dumps(r) + "\n"); f.flush()
            print(json.dumps({"done": i + 1, "of": len(jobs), "t": round(time.time() - t0), **{k: r.get(k) for k in ("case", "s", "class", "error")}}),
                  file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
