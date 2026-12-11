#!/bin/bash
# Refresh the bundled pay index and precompute verdicts for the newest drops, on drun (Fly/Daytona machines), then
# copy the results into data/index and data/whys of this checkout. Read-only against the public archive; no paid
# endpoints. Run from the repo root:
#   scripts/index/refresh.sh SHARD_DIR [NEW_DROPS_TO_PRECOMPUTE=300] [MACHINES=8]
# SHARD_DIR keeps every points shard (shard*.json.gz) between runs: each refresh scans only the blocks after the newest
# shard's end (one new shard), takes a new head snapshot, and merges all shards into data/index/.
set -euo pipefail
SHARDS=$(realpath "$1"); NPRE=${2:-300}; K=${3:-8}
REPO=$(git rev-parse --show-toplevel); cd "$REPO"
SETUP="pip install -q 'bittensor>=11.3,<12' numpy"
mkdir -p "$SHARDS"
read START FIRST DENSE <<<"$(python3 -c "
import glob, gzip, json
sh = [json.load(gzip.open(f)) for f in glob.glob('$SHARDS/shard*.json.gz')]
dense = all('tempo' in s for s in sh) or bool(glob.glob('$SHARDS/shard_dense_*'))  # pre-tempo shards need one dense backfill
print(max((s['end'] for s in sh), default=0), min((s['start'] for s in sh), default=0), int(dense))")"
# the archive's backends lag the chain head by up to hundreds of blocks: take the lowest head of several reads
HEAD=$(python3 -c "
import json, urllib.request
def h():
    r = urllib.request.Request('https://archive.chain.opentensor.ai', data=json.dumps({'jsonrpc':'2.0','id':1,'method':'chain_getHeader','params':[]}).encode(), headers={'Content-Type':'application/json'})
    return int(json.load(urllib.request.urlopen(r, timeout=30))['result']['number'], 16)
print(min(h() for _ in range(12)) - 300)")
[ "$START" = 0 ] && START=$((HEAD - 14 * 7200))
NAME="shard_${START}_${HEAD}.json.gz"
echo "scan $START..$HEAD -> $SHARDS/$NAME"
W=$(mktemp -d); git ls-files -co --exclude-standard | tar -cf - -T - | tar -xf - -C "$W"; mkdir -p "$W/out"
BACK=""
DCH=${DENSE_MACHINES:-6}
if [ "$DENSE" = 0 ] && [ "$FIRST" != 0 ]; then  # SN1-style gaps in old shards: dense backfill in DCH slices, side by side
  for j in $(seq 0 $((DCH-1))); do
    a=$((FIRST + (START - FIRST) * j / DCH)); b=$((FIRST + (START - FIRST) * (j + 1) / DCH))
    ( cd "$W" && drun --timeout 90 --setup "$SETUP" -- bash -c "PYTHONPATH=. python scripts/index/build_index.py points --start $a --end $b --step 180 --dense-only --out out/shard_dense_${a}_${b}.json.gz" ) > "$W/dense_$j.log" 2>&1 &
    BACK=1; sleep 2
  done
fi
( cd "$W" && drun --timeout 90 --setup "$SETUP" -- bash -c "PYTHONPATH=. python scripts/index/build_index.py points --start $START --end $HEAD --step 180 --out out/$NAME && for t in 1 2 3; do PYTHONPATH=. python scripts/index/build_index.py head --block $HEAD --out out/head.json.gz && break; sleep 60; done; test -s out/head.json.gz" )
wait
cp "$W/out/$NAME" "$SHARDS/"; cp "$W/out/head.json.gz" "$SHARDS/head.json.gz"; [ -n "$BACK" ] && cp "$W"/out/shard_dense_*.json.gz "$SHARDS/"
python3 scripts/index/merge.py "$SHARDS"/shard*.json.gz --head "$SHARDS/head.json.gz" --out data/index
# newest drops without a bundled verdict
python3 - "$NPRE" > "$W/drops.json" <<'EOF'
import json, os, sys
m = json.load(open("data/index/meta.json"))
have = {f[:-5] for f in os.listdir("data/whys")}
ds = sorted((d for d in m["drops"] if f"{d['netuid']}_{d['uid']}_{d['E2']}" not in have), key=lambda d: -d["E2"])
print(json.dumps(ds[:int(sys.argv[1])]))
EOF
cp "$W/drops.json" "$W/out/drops.json"
PSETUP='curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null 2>&1 && ~/.local/bin/uv venv -q -p 3.14 /tmp/v && ~/.local/bin/uv pip install -q -p /tmp/v/bin/python "bittensor>=11.3,<12" numpy'
mkdir -p "$W/nz"; cp native-zst/*.zst "$W/nz/" 2>/dev/null || true
for i in $(seq 0 $((K-1))); do
  ( cd "$W" && drun --guest p1-6g --timeout 120 --setup "$PSETUP" -- bash -c "/tmp/v/bin/python -c 'import compression.zstd as z,pathlib,os
for f in pathlib.Path(\"nz\").glob(\"*.zst\"):
    d=pathlib.Path(\"/tmp/nb\")/f.stem; d.mkdir(parents=True,exist_ok=True); p=d/\"replay-runner\"; p.write_bytes(z.decompress(f.read_bytes())); os.chmod(p,0o755)' && YUMA_NATIVE_BIN_DIR=/tmp/nb PYTHONPATH=. /tmp/v/bin/python scripts/index/precompute.py out/drops.json --shard $i --nshards $K --workers 2 --out out/whys --cache /tmp/cache" > "$W/pre_$i.log" 2>&1 ) &
  sleep 2
done
wait
mkdir -p data/whys; cp "$W"/out/whys/*.json data/whys/ 2>/dev/null || true
echo "bundled $(ls "$W"/out/whys 2>/dev/null | wc -l) new verdicts; logs in $W"
