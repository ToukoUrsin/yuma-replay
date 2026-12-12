"""Trace every weight-row change behind a stored verdict's evidence table (yumareplay.why.row_changes).

  python scripts/refresh_attribution.py data/whys [--only N_U_E ...]
For each stored verdict with an evidence table, the validators the table lists (the smallest set and every input that
brings back 1% or more alone, at most 5: why.table_rows) get their attribution read again from the archive:
every set_weights / reveal between E1 and E2 with the raw u16 weight on the UID before -> after, and the block the E1
row was set at. Storage and event reads only; the replay numbers (restored, u16, rao) are not touched.
"""
from __future__ import annotations

import argparse, json, sys, time
from pathlib import Path

from yumareplay import why as W
from yumareplay.whydata import Archive


def refresh(r: dict, A: Archive) -> bool:
    singles, E = r.get("singles") or [], r.get("epochs") or {}
    E1, E2, n, uid = E.get("E1"), E.get("E2"), r.get("netuid"), r.get("uid")
    if not singles or not E1 or not E2:
        return False
    cr = bool(r.get("commit_reveal"))
    have = {a.get("validator"): a for a in r.get("attribution") or [] if a.get("validator") is not None}
    other = [a for a in r.get("attribution") or [] if a.get("validator") is None]
    named = [tuple(s["input"]) for s in (r.get("minimal_set") or {}).get("steps") or []] or [tuple(singles[0]["input"])]
    for t in W.table_rows(singles, r.get("minimal_set")):
        if tuple(t["input"]) not in named:
            named.append(tuple(t["input"]))
    by = {tuple(s["input"]): s for s in singles}
    out, changed = [], False
    for inp in named[:8]:
        if inp[0] != "row":
            continue
        v = inp[1]
        a = dict(have.get(v) or {"validator": v, "hotkey": by[inp].get("hotkey") or ""})
        h0 = a.get("history") or {}
        if h0 and "E1_read_at" not in h0 and not cr and (h0.get("e1_row_set_at") == E1 or
                                                        any(c["block"] == E2 for c in h0.get("changes") or [])):
            del a["history"]   # traced before a set_weights inside an epoch's own block was put after that epoch
            a.pop("moved_at", None)
        if "history" not in a:
            # the row changes only (LastUpdate, Weights rows, the events of each change block): the stored
            # attribution's commit and ghost reads are kept as they were
            h = W.row_changes(A, n, v, a["hotkey"], uid, E1, E2, cr)
            a["history"] = h
            mv = [c for c in h["changes"] if c["w_u16_before"] != c["w_u16_after"]]
            if mv:
                m = max(reversed(mv), key=lambda c: abs(c["w_u16_before"] - c["w_u16_after"]))
                a["moved_at"] = {k: m[k] for k in ("block", "kind", "w_u16_before", "w_u16_after", "extrinsics")}
            if v not in have:  # a table row the stored verdict never traced: its newest row change, from the history
                last = next((c for c in reversed(h["changes"]) if c["w_u16_before"] != c["w_u16_after"]
                             or c["row_sum_before"] != c["row_sum_after"]), None)
                a.update(row_change_block=last["block"] if last else None, kind=last["kind"] if last else None,
                         extrinsics=last["extrinsics"] if last else [],
                         w_on_uid_u16_before_after=[last["w_u16_before"], last["w_u16_after"]] if last else None,
                         row_sum_before_after=[last["row_sum_before"], last["row_sum_after"]] if last else None)
                if not last:
                    a["note"] = "weight row identical at E1 and E2 (only its last_update / activity changed)"
            changed = True
        out.append(a)
    keep = [a for v, a in have.items() if v not in {x.get("validator") for x in out}]
    r["attribution"] = out + keep + other
    return changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--cache")
    ap.add_argument("--reverse", action="store_true", help="newest file names first (a second process meeting the first)")
    a = ap.parse_args()
    A = Archive(root=a.cache) if a.cache else Archive()
    fs = sorted(Path(a.dir).glob("*.json"))
    if a.only:
        fs = [f for f in fs if f.stem in set(a.only)]
    if a.reverse:
        fs.reverse()
    t0 = time.time()
    for i, f in enumerate(fs):
        r = json.loads(f.read_text())
        for k in range(3):
            try:
                ch = refresh(r, A)
                break
            except Exception as e:  # noqa: BLE001 - a refused read: reconnect and retry, then skip
                print(json.dumps({"case": f.stem, "error": str(e)[:200]}), flush=True)
                A._st = None
                time.sleep(20)
        else:
            continue
        if ch:
            f.write_text(json.dumps(r, default=str))
        print(json.dumps({"i": i, "case": f.stem, "changed": ch, "s": round(time.time() - t0, 1), "reads": dict(A.stats)}), flush=True)


if __name__ == "__main__":
    sys.exit(main())
