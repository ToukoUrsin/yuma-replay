#!/bin/bash
# Build the Yuma Debugger native runner (subtensor's own pallet test binary with harness/replay_harness.rs)
# for one or more subtensor git tags. Run it on a build machine, never on the shared box:
#   cd native && drun --guest p16-32g --timeout 90 -- bash build.sh v502 v501
# Output: out/<tag>/replay-runner (stripped test binary), out/<tag>/info.txt (commit, rustc, sha256, glibc), build logs.
set -u
HERE=$(pwd); mkdir -p out
log() { echo "[$(date -u +%H:%M:%S)] $*" | tee -a "$HERE/out/build.log"; }
log "host: $(nproc) cpus, $(free -g | awk '/Mem/{print $2}') GB, $(. /etc/os-release; echo $PRETTY_NAME), $(ldd --version | head -1)"
if ! command -v cargo >/dev/null; then
  curl -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain none >/dev/null 2>&1
fi
source "$HOME/.cargo/env" 2>/dev/null || true
(command -v clang && command -v protoc) >/dev/null 2>&1 || (sudo apt-get update -qq && sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq clang libclang-dev protobuf-compiler build-essential pkg-config libssl-dev >/dev/null) 2>&1 | tail -2
export CARGO_NET_GIT_FETCH_WITH_CLI=true CARGO_NET_RETRY=5 SKIP_WASM_BUILD=1 CARGO_TERM_COLOR=never CARGO_INCREMENTAL=0
export CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0 CARGO_PROFILE_RELEASE_DEBUG=0
export CARGO_TARGET_DIR=/tmp/target
[ -d /tmp/st ] || git clone -q --filter=blob:none https://github.com/opentensor/subtensor.git /tmp/st
for TAG in "$@"; do
  cd /tmp/st
  git checkout -q -f "$TAG" && git clean -qfd pallets/subtensor/src/tests || { log "$TAG: checkout failed"; continue; }
  cp "$HERE/harness/replay_harness.rs" pallets/subtensor/src/tests/replay_harness.rs
  grep -q "mod replay_harness" pallets/subtensor/src/tests/mod.rs || echo "mod replay_harness;" >> pallets/subtensor/src/tests/mod.rs
  COMMIT=$(git rev-parse HEAD)
  SPEC=$(grep -m1 -o "spec_version: [0-9]*" runtime/src/lib.rs | awk '{print $2}')
  log "$TAG: commit $COMMIT spec_version $SPEC rustc $(rustc --version 2>/dev/null)"
  mkdir -p "$HERE/out/$TAG"
  t0=$(date +%s)
  cargo test -p pallet-subtensor --lib --no-run --message-format=json > "$HERE/out/$TAG/cargo.json" 2> "$HERE/out/$TAG/build.log"
  rc=$?; t1=$(date +%s)
  log "$TAG: build rc=$rc in $((t1-t0)) s"
  tail -5 "$HERE/out/$TAG/build.log" | tee -a "$HERE/out/build.log"
  [ $rc -ne 0 ] && continue
  EXE=$(grep '"executable":"' "$HERE/out/$TAG/cargo.json" | grep -o '"executable":"[^"]*pallet_subtensor-[^"]*"' | tail -1 | cut -d'"' -f4)
  rm -f "$HERE/out/$TAG/cargo.json"
  cp "$EXE" "$HERE/out/$TAG/replay-runner" && strip "$HERE/out/$TAG/replay-runner"
  SHA=$(sha256sum "$HERE/out/$TAG/replay-runner" | cut -d' ' -f1)
  GLIBC=$(objdump -T "$HERE/out/$TAG/replay-runner" | grep -o 'GLIBC_[0-9.]*' | sort -uV | tail -1)
  # smoke: list the harness test
  "$HERE/out/$TAG/replay-runner" --list 2>/dev/null | grep replay_harness | head -1 > "$HERE/out/$TAG/list.txt"
  {
    echo "tag $TAG"; echo "commit $COMMIT"; echo "spec_version $SPEC"; echo "rustc $(rustc --version)";
    echo "sha256 $SHA"; echo "bytes $(stat -c %s "$HERE/out/$TAG/replay-runner")"; echo "max_glibc $GLIBC";
    echo "build_seconds $((t1-t0))"; echo "built_on $(. /etc/os-release; echo $PRETTY_NAME) $(nproc)cpu";
    echo "built_at $(date -u +%Y-%m-%dT%H:%M:%SZ)"; echo "test $(cat "$HERE/out/$TAG/list.txt")"
  } > "$HERE/out/$TAG/info.txt"
  cat "$HERE/out/$TAG/info.txt" | tee -a "$HERE/out/build.log"
  # run every input in inputs/ (optional smoke)
  for IN in "$HERE"/inputs/*.txt; do
    [ -f "$IN" ] || continue
    name=$(basename "$IN" .txt)
    REPLAY_INPUT="$IN" REPLAY_OUTPUT="$HERE/out/$TAG/$name.out" REPLAY_TRACE="$HERE/out/$TAG/$name.trace" \
      "$HERE/out/$TAG/replay-runner" tests::replay_harness::replay_harness --exact --test-threads=1 > "$HERE/out/$TAG/$name.log" 2>&1
    log "$TAG $name: rc=$? $(head -1 "$HERE/out/$TAG/$name.out" 2>/dev/null)"
  done
done
log done
