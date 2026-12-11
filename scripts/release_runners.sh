#!/usr/bin/env bash
# Upload the prebuilt replay runners (one gzip per subtensor runtime tag) as assets of one GitHub release, so
# `yuma why` on a pip install can fetch the runner for the runtime that ran an epoch (yumareplay/native.py,
# ensure_runner) and check it against the sha256 pinned in native/runners.json.
#
#   scripts/release_runners.sh [ASSET_DIR]     # default: the pipeline's release-assets folder
#
# ASSET_DIR holds replay-runner-<tag>-linux-x86_64.gz and SHA256SUMS (gzip -9 -n of native-bin/<tag>/replay-runner).
# Needs gh logged in with write access to the repo named in native/runners.json. Refuses to upload when a file's sha256
# differs from native/runners.json. Idempotent: an existing release gets missing assets added (--clobber replaces).
set -euo pipefail
cd "$(dirname "$0")/.."
DIR=${1:-/bulk2/runs/hackathons-pipeline/events/hackquest-2026-bittensor-global-hackathon/release-assets}
read -r REPO REL < <(python3 -c 'import json; m=json.load(open("native/runners.json")); print(m["repo"], m["release"])')
mapfile -t ASSETS < <(python3 -c 'import json; m=json.load(open("native/runners.json")); [print(r["asset"]) for r in m["runners"].values()]')

(cd "$DIR" && sha256sum -c SHA256SUMS)
python3 - "$DIR" <<'EOF'
import hashlib, json, pathlib, sys
d = pathlib.Path(sys.argv[1]); m = json.load(open("native/runners.json"))
for tag, r in m["runners"].items():
    h = hashlib.sha256((d / r["asset"]).read_bytes()).hexdigest()
    if h != r["gz_sha256"]:
        sys.exit(f"{r['asset']}: sha256 {h} != native/runners.json {r['gz_sha256']}")
print(f"{len(m['runners'])} assets match native/runners.json")
EOF

FILES=("${ASSETS[@]/#/$DIR/}" "$DIR/SHA256SUMS")
NOTES="Prebuilt subtensor epoch runners (pallet-subtensor test binary + native/harness, per runtime tag), linux x86_64, glibc 2.39+. Fetched and sha256-checked by \`yuma why\` (native/runners.json). Build: native/BUILD.md."
if gh release view "$REL" --repo "$REPO" > /dev/null 2>&1; then
  gh release upload "$REL" --repo "$REPO" "${FILES[@]}" ${CLOBBER:+--clobber}
else
  gh release create "$REL" --repo "$REPO" --title "Replay runners ($REL)" --notes "$NOTES" "${FILES[@]}"
fi
echo "release $REL on $REPO: ${#FILES[@]} files"
