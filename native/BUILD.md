# Native runner: build, binaries, how the app gets them

The runner is subtensor's own `pallet-subtensor` unit-test binary, built at a git tag with one extra test file,
`harness/replay_harness.rs`. That test loads a recorded epoch (raw storage), applies optional overrides, calls the
pallet's real `epoch_with_mechanism_budgets` (the call `distribute_emission` makes on chain), and writes the
stored outputs, per-hotkey payouts, the `IncentiveAlphaEmittedToMiners` events and (with `REPLAY_TRACE`) every
log line with its source file and line. No subtensor code is changed.

## Build command

Builds never run on the shared box. From a directory holding `build.sh` and `harness/`:

```
drun --guest p16-32g --timeout 90 -- bash build.sh v502 v501
```

`build.sh` clones github.com/opentensor/subtensor (blob-less), and for each tag: checks it out, copies the harness
into `pallets/subtensor/src/tests/`, appends `mod replay_harness;`, runs
`SKIP_WASM_BUILD=1 CARGO_PROFILE_TEST_DEBUG=0 cargo test -p pallet-subtensor --lib --no-run`, copies and strips the test
executable to `out/<tag>/replay-runner`, and writes `out/<tag>/info.txt` (commit, spec, rustc, sha256, size, highest
glibc symbol). Several tags in one run share `CARGO_TARGET_DIR`, so the second tag is cheaper.

## Binaries (outside git)

`/bulk2/runs/hackathons-pipeline/events/hackquest-2026-bittensor-global-hackathon/native-bin/<tag>/replay-runner`
(plus `info.txt` and the cargo log). Built 11.12.2026 on a drun Fly machine (p16-32g, 4 CPUs reported, Debian 13 trixie).

| Tag | Spec | Commit | sha256 | Size | Build time | Needs glibc |
|---|---|---|---|---|---|---|
| v502 | 502 | 5bc718c48d93444b17787504affebda7999fd53a | `87c8acd3c5d34b768b66593a7eb9947fb9a4ca64fa9dc12d681dadd6f97efe3a` | 23,577,312 B | 494 s (cold) | 2.39+ |
| v501 | 501 | 5e9fae3aaddeb94f1501307b49ec7f4edede1bfb | `bf87d86d1f4cbb41127fe1a7df57c1d6471dbd4dbc5aac3cca11e08977cd8cf4` | 23,401,184 B | 400 s (after v502, shared target dir) | 2.39+ |

rustc 1.89.0 (the toolchain pinned by each tag's `rust-toolchain.toml`). Both binaries ran the harness on a smoke
input in the build job (rc 0). Raw `info.txt`:

```
tag v502
commit 5bc718c48d93444b17787504affebda7999fd53a
spec_version 502
rustc rustc 1.89.0 (29483883e 2025-08-04)
sha256 87c8acd3c5d34b768b66593a7eb9947fb9a4ca64fa9dc12d681dadd6f97efe3a
bytes 23577312
max_glibc GLIBC_2.39
build_seconds 494
built_on Debian GNU/Linux 13 (trixie) 4cpu
built_at 2026-12-11T03:56:07Z
test tests::replay_harness::replay_harness: test

tag v501
commit 5e9fae3aaddeb94f1501307b49ec7f4edede1bfb
spec_version 501
rustc rustc 1.89.0 (29483883e 2025-08-04)
sha256 bf87d86d1f4cbb41127fe1a7df57c1d6471dbd4dbc5aac3cca11e08977cd8cf4
bytes 23401184
max_glibc GLIBC_2.39
build_seconds 400
built_on Debian GNU/Linux 13 (trixie) 4cpu
built_at 2026-12-11T04:02:49Z
test tests::replay_harness::replay_harness: test
```

## Running it

```
REPLAY_INPUT=input.txt REPLAY_OUTPUT=out.txt [REPLAY_OVERRIDES=ov.txt] [REPLAY_TRACE=trace.log] \
  ./replay-runner tests::replay_harness::replay_harness --exact --test-threads=1
```

`yumareplay/native.py` does this (`run()` / `run_pinned()`), and finds the binary at
`$YUMA_NATIVE_BIN_DIR/<tag>/replay-runner` (default: the bulk path above). The tag comes from
`native/spec_tags.json` (spec that executed block E -> tag). Without `REPLAY_INPUT` the test returns at once, so the
binary is harmless if someone runs the whole test list.

## Which tag for which block

`native/spec_tags.json` (made by `spec_timeline.py`, 62 days back from archive block 9,695,604) lists the block
range each spec executed on finney and the git tag and commit for each spec (all 21 tags checked: the tag's
`runtime/src/lib.rs` has that `spec_version`). Spec 502 has executed blocks from 9,695,242; spec 501 executed
9,693,958-9,695,241. A new runtime needs: a new row (re-run `spec_timeline.py 62` on drun, then
`--tags spec_tags.json <subtensor clone>`) and a new build (`build.sh vNNN`, about 8 min).

## How the web app gets the binaries (plan; nothing here is deployed yet)

A Docker multi-stage Rust build in the app image is too heavy (8 min and 30 GB machine per tag on every deploy).
The binaries are 23.5 MB each, self-contained except glibc/libgcc, so they are shipped as files:

1. **Copy into the image at deploy (current and previous runtime).** A deploy script copies
   `native-bin/<tag>/replay-runner` for the current spec and the one before it into a git-ignored `native-bin/` in the
   repo before `fly deploy` (Fly's builder uploads untracked files unless `.dockerignore` excludes them), and the
   Dockerfile adds `COPY native-bin /app/native-bin` and `ENV YUMA_NATIVE_BIN_DIR=/app/native-bin`. The script checks
   each file's sha256 against this table first. Cost: about 47 MB of image for two tags.
2. **pip installs and missing tags: a GitHub release asset (implemented).** Each built tag is one asset
   `replay-runner-<tag>-linux-x86_64.gz` (gzip -9 -n) plus `SHA256SUMS` on the release named in `native/runners.json`,
   which pins the sha256 of each asset and of each unpacked runner and ships inside the package
   (`yumareplay.native_data`). `native.ensure_runner(tag)` looks in `$YUMA_NATIVE_BIN_DIR/<tag>/`, then
   `~/.cache/yumareplay/runners/<tag>/` (`YUMA_RUNNER_CACHE`), else downloads the asset (`YUMA_RUNNER_URL` overrides the
   base URL, e.g. `file:///path/` in tests), checks both hashes, `chmod +x`, and caches it. Not linux x86_64, glibc
   older than 2.39, a failed download or a hash mismatch: `yuma why` runs the Python port and labels the answer
   PYTHON FALLBACK with the reason. Upload: `scripts/release_runners.sh` (gh, repo write access; checks every hash first).
3. **Base image must have glibc 2.39 or newer.** The binaries need GLIBC_2.39 symbols, so Debian 12 bookworm (2.36)
   cannot run them. Pin the app's base to `python:3.12-slim-trixie` (glibc 2.41, the distro the binaries were built
   on) instead of the floating `python:3.12-slim`. The machine size (shared-cpu-1x, 512 MB) is enough: a 256-UID
   epoch replays in under 10 ms and the whole runner process takes well under a second.

New runtime release checklist: `spec_timeline.py` -> `build.sh vNNN` on drun -> copy to `native-bin/vNNN/` -> add the
sha256 here -> validate (`validate.py`) -> redeploy with the new pair of baked tags.
