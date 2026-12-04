#!/usr/bin/env bash
# The checks a CI job runs: tests, every published number recomputed from the recorded chain inputs,
# and strict replays of recorded epochs against the incentive, dividends and consensus the chain stored.
# Exits non-zero on any failure.
# Works in a git checkout or a plain copy of the repo.
set -euo pipefail
cd "$(dirname "$0")/.."
pytest -q
before=$(mktemp)
cp data/verify.jsonl "$before"
python scripts/make_numbers.py > /dev/null
cmp -s "$before" data/verify.jsonl || { echo "ci: data/verify.jsonl changed when recomputed"; diff "$before" data/verify.jsonl | head -20; exit 1; }
for n in 18 22 64; do yumareplay --offline "data/epochs/$n.json" check "$n"; done
echo "ci: ok"
