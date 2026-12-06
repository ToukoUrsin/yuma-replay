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
# pre-flight: SN13 validator UID 3's recorded row passes a 50% clipping limit; moving it all to miner 10 is refused
yumareplay --offline data/epochs/13.json preflight 13 3 --max-clipped 0.5 > /dev/null
if yumareplay --offline data/epochs/13.json preflight 13 3 --weights '{"10": 1}' --max-drop 0.05 > /dev/null; then echo "ci: pre-flight let a bad row through"; exit 1; fi
echo "ci: ok"
