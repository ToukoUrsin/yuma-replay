"""One UID's path through subtensor's epoch, read from the native runner's log trace.

The runner logs every intermediate of run_epoch.rs (file:line + value). For one UID this keeps, per log point in order:
a scalar as it is, a per-UID vector's entry for that UID, and a sparse matrix's column for that UID (which validators
put weight/bond on it). Values are exactly what subtensor's own code logged; nothing is recomputed here."""
from __future__ import annotations

from . import native as N

MAX_COL = 6


def _num(x):
    if isinstance(x, bool) or x is None:
        return x
    if isinstance(x, (int, float)):
        return x
    return None


def uid_trace(text: str, n: int, uid: int, row: bool = False) -> list[dict]:
    """row=False: a matrix step shows the UID's column (who puts weight/bond on it, the miner side); row=True: the UID's
    own row (where a validator's weights and bonds go, the validator side)."""
    out, seen = [], set()
    for f, ln, msg in N.trace_records(text):
        if "run_epoch.rs" not in f:
            continue
        name, sep, raw = msg.partition(": ")
        name = name.strip()
        src = f"{f.split('/')[-1]}:{ln}"
        if (src, name) in seen:
            continue        # first epoch run only (a multi-mechanism subnet logs once per mechanism)
        seen.add((src, name))
        step = {"src": src, "file": f, "line": ln, "name": name}
        if not sep:
            step["kind"] = "note"
            out.append(step)
            continue
        val = N._pyval(raw.strip())
        if row and isinstance(val, list) and len(val) == n and all(isinstance(r, list) for r in val):
            ent = [[e[0], e[1]] for e in (val[uid] if uid < len(val) else []) if isinstance(e, list) and len(e) == 2 and _num(e[1])]
            ent.sort(key=lambda c: -abs(c[1]))
            step.update(kind="row", n_rows=len(ent), sum=round(sum(c[1] for c in ent), 9), top=ent[:MAX_COL])
        elif isinstance(val, list) and len(val) == n and all(isinstance(r, list) for r in val):
            col = []
            for v, row in enumerate(val):
                for e in row:
                    if isinstance(e, list) and len(e) == 2 and e[0] == uid and _num(e[1]):
                        col.append([v, e[1]])
            col.sort(key=lambda c: -abs(c[1]))
            step.update(kind="column", n_rows=len(col), sum=round(sum(c[1] for c in col), 9), top=col[:MAX_COL])
        elif isinstance(val, list) and len(val) == n:
            step.update(kind="uid", value=val[uid] if uid < len(val) else None)
        elif _num(val) is not None or isinstance(val, str):
            step.update(kind="scalar", value=val)
        else:
            step.update(kind="scalar", value=raw.strip()[:120])
        out.append(step)
    return out
