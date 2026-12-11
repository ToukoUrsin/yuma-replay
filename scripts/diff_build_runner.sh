#!/usr/bin/env bash
# Build the yuma diff epoch runner for one subtensor source tree (any ref: a release tag, a PR head, a commit).
# The runner is pallet-subtensor's own unit-test binary with native/harness/replay_harness.rs added as one more
# test file; no subtensor code is changed.
#
#   scripts/diff_build_runner.sh SUBTENSOR_DIR REF OUT_DIR
#
# SUBTENSOR_DIR  a git clone of opentensor/subtensor (or a fork). REF: a tag/branch/commit to check out first,
#                or "." to build the tree as it is (a PR checkout). The tree is restored afterwards.
# OUT_DIR        gets replay-runner (stripped) and info.txt (ref, commit, spec_version, rustc, sha256, build seconds).
# Env: CARGO_TARGET_DIR (share it between base and head: the second build is incremental),
#      YUMA_HARNESS (default: native/harness/replay_harness.rs next to this script).
set -euo pipefail
SRC=$(cd "$1" && pwd); REF=$2; OUT=$3
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
HARNESS=${YUMA_HARNESS:-$HERE/../native/harness/replay_harness.rs}
mkdir -p "$OUT"; OUT=$(cd "$OUT" && pwd)
export CARGO_NET_GIT_FETCH_WITH_CLI=true CARGO_NET_RETRY=5 SKIP_WASM_BUILD=1 CARGO_TERM_COLOR=never CARGO_INCREMENTAL=0
export CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0
export CARGO_TARGET_DIR=${CARGO_TARGET_DIR:-$SRC/target}
cd "$SRC"
if [ "$REF" != "." ]; then
  git checkout -q -f "$REF" 2>/dev/null || { git fetch -q origin "$REF" && git checkout -q -f FETCH_HEAD; }
fi
T=pallets/subtensor/src/tests
cleanup() { rm -f "$SRC/$T/replay_harness.rs"; git -C "$SRC" checkout -q -- "$T/mod.rs" 2>/dev/null || true; }
trap cleanup EXIT
cp "$HARNESS" "$T/replay_harness.rs"
grep -q "^mod replay_harness;" "$T/mod.rs" || echo "mod replay_harness;" >> "$T/mod.rs"
COMMIT=$(git rev-parse HEAD)
SPEC=$(grep -m1 -o "spec_version: [0-9]*" runtime/src/lib.rs | awk '{print $2}')
echo "[yuma] building runner: ref $REF commit $COMMIT spec_version $SPEC target $CARGO_TARGET_DIR" >&2
t0=$(date +%s)
if ! cargo test -p pallet-subtensor --lib --no-run --message-format=json > "$OUT/cargo.json" 2> "$OUT/build.log"; then
  tail -30 "$OUT/build.log" >&2; echo "[yuma] build failed for $REF" >&2; exit 1
fi
t1=$(date +%s)
EXE=$(grep -o '"executable":"[^"]*pallet_subtensor-[^"]*"' "$OUT/cargo.json" | tail -1 | cut -d'"' -f4)
rm -f "$OUT/cargo.json"
[ -n "$EXE" ] || { echo "[yuma] no test executable in cargo output" >&2; exit 1; }
cp "$EXE" "$OUT/replay-runner"; strip "$OUT/replay-runner" 2>/dev/null || true
"$OUT/replay-runner" --list > "$OUT/list.txt" 2>/dev/null || true
grep -q "replay_harness: test" "$OUT/list.txt" || { echo "[yuma] harness test missing in $EXE" >&2; exit 1; }
{
  echo "ref $REF"; echo "commit $COMMIT"; echo "spec_version $SPEC"; echo "rustc $(rustc --version)"
  echo "sha256 $(sha256sum "$OUT/replay-runner" | cut -d' ' -f1)"; echo "bytes $(stat -c %s "$OUT/replay-runner")"
  echo "build_seconds $((t1 - t0))"; echo "built_on $(. /etc/os-release; echo "$PRETTY_NAME") $(nproc)cpu"
  echo "built_at $(date -u +%Y-%m-%dT%H:%M:%SZ)"
} > "$OUT/info.txt"
cat "$OUT/info.txt" >&2
