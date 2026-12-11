#!/usr/bin/env bash
# Baseline test (E3). Archive-heavy steps run on drun; analysis is offline from the cached inputs.
# WORK = a scratch dir holding a copy of yumareplay/ and these scripts (outputs land there).
set -euo pipefail
WORK=${WORK:?set WORK}
cd "$WORK"
SETUP="pip install -q 'bittensor>=11.3,<12' numpy"
drun --timeout 60 --setup "$SETUP" -- python scan.py --days 10 --step 2400 --out candidates.json > scan.log 2>&1
python3 select_cases.py --n 50 --per-subnet 2
# two machines, one shard each (run these two at the same time, nothing else)
drun --timeout 120 --setup "$SETUP" -- python fetch.py selected.json --shard 0 --nshards 2 > fetch_0.log 2>&1 &
drun --timeout 120 --setup "$SETUP" -- python fetch.py selected.json --shard 1 --nshards 2 > fetch_1.log 2>&1
wait
python analyze.py --sel selected.json --inputs inputs --out cases.jsonl > analyze.log 2>&1
python summarize.py cases.jsonl > summary.json
python make_result.py --work . --out RESULT.md --claim "..."
