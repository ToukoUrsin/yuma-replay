"""Pick the test cases from the scan by script, not by hand.

Eligible candidates (see scan.py) are de-duplicated, shuffled with a fixed seed, and taken in that order with at most
--per-subnet cases per subnet and at most one case per (subnet, epoch), until --n cases are picked. Output: selected.json."""
import argparse, json, random
from collections import Counter

ap = argparse.ArgumentParser()
ap.add_argument("--cands", default="candidates.json")
ap.add_argument("--out", default="selected.json")
ap.add_argument("--n", type=int, default=48)
ap.add_argument("--per-subnet", type=int, default=2)
ap.add_argument("--seed", type=int, default=20261211)
a = ap.parse_args()
d = json.load(open(a.cands))
el, seen = [], set()
for c in d["candidates"]:
    k = (c["netuid"], c["uid"], c["E2"])
    if c.get("eligible") and k not in seen:
        seen.add(k); el.append(c)
el.sort(key=lambda c: (c["netuid"], c["E2"], c["uid"]))
random.Random(a.seed).shuffle(el)
per, ep, sel = Counter(), set(), []
for c in el:
    if per[c["netuid"]] >= a.per_subnet or (c["netuid"], c["E2"]) in ep:
        continue
    per[c["netuid"]] += 1; ep.add((c["netuid"], c["E2"])); sel.append(c)
    if len(sel) >= a.n:
        break
out = {"rule": vars(a), "eligible": len(el), "eligible_subnets": len({c["netuid"] for c in el}),
       "eligible_commit_reveal": sum(c["commit_reveal"] for c in el), "selected": sel}
json.dump(out, open(a.out, "w"), indent=1)
print(json.dumps({"eligible": len(el), "subnets": out["eligible_subnets"], "selected": len(sel),
                  "selected_subnets": len({c["netuid"] for c in sel}), "selected_cr": sum(c["commit_reveal"] for c in sel)}))
