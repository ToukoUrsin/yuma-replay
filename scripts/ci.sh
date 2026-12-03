#!/usr/bin/env bash
# The checks a CI job runs: tests, every published number recomputed from the recorded chain inputs,
# and replays of recorded epochs against the incentive the chain stored. Exits non-zero on any failure.
set -euo pipefail
cd "$(dirname "$0")/.."
pytest -q
python scripts/make_numbers.py > /dev/null
git diff --exit-code -- data/verify.jsonl
for n in 18 22 64; do yumareplay --offline "data/epochs/$n.json" check "$n"; done
echo "ci: ok"
