#!/usr/bin/env bash
# Steps of the composite Action's diff command (action.yml): refs | runners | diff.
# Everything lives under ~/.yuma-diff: runners/<commit>/replay-runner, target/ (cargo), cache/epochs/, out/.
set -euo pipefail
ACTION=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
Y=$HOME/.yuma-diff; mkdir -p "$Y/runners" "$Y/out" "$Y/cache/epochs"
out() { echo "$1=$2" >> "${GITHUB_OUTPUT:-/dev/null}"; echo "  $1=$2"; }
now() { date +%s; }
resolve() {  # ref -> commit sha (fetches the ref when a shallow checkout lacks it)
  git -C "$SRC" rev-parse -q --verify "$1^{commit}" 2>/dev/null && return
  git -C "$SRC" fetch -q --no-tags origin "$1" 2>/dev/null && git -C "$SRC" rev-parse -q --verify "FETCH_HEAD^{commit}" && return
  echo "::error::cannot resolve subtensor ref $1 in $SRC" >&2; return 1
}
label() {  # ref sha -> short label for the report
  case "$1" in ""|HEAD) echo "${2:0:10}" ;; *) [ "${1:0:10}" = "${2:0:10}" ] && echo "${2:0:10}" || echo "$1 (${2:0:10})" ;; esac
}

case "$1" in
refs)
  git config --global --add safe.directory "$(cd "$SRC" && pwd)" 2>/dev/null || true
  CUR=$(git -C "$SRC" rev-parse HEAD)
  HEAD_REF=${IN_HEAD:-HEAD}
  HEAD_SHA=$(resolve "$HEAD_REF")
  if [ "$PREPARE" = true ]; then BASE_SHA=""; BASE_NAME=""
  else
    BASE_REF=${IN_BASE:-${PR_BASE:-}}
    [ -n "$BASE_REF" ] || { echo "::error::yuma diff needs a base: run on pull_request or set the base input"; exit 2; }
    BASE_SHA=$(resolve "$BASE_REF"); BASE_NAME=$(label "$BASE_REF" "$BASE_SHA")
  fi
  HEAD_NAME=$(label "$HEAD_REF" "$HEAD_SHA")
  [ -n "${PR_HEAD:-}" ] && [ -z "${IN_HEAD:-}" ] && [ "$HEAD_SHA" != "$PR_HEAD" ] && HEAD_NAME="PR merge ${HEAD_SHA:0:10}"
  out base-sha "$BASE_SHA"; out head-sha "$HEAD_SHA"; out checked-out "$CUR"
  out base-name "$BASE_NAME"; out head-name "$HEAD_NAME"
  out harness "$(cat "$ACTION/native/harness/replay_harness.rs" "$ACTION/scripts/diff_build_runner.sh" | sha256sum | cut -c1-16)"
  out lock "$(sha256sum "$SRC/Cargo.lock" | cut -c1-16)"
  out sample "$(echo "${SUBNETS:-default}|${EPOCHS:-1}" | sha256sum | cut -c1-12)"
  out day "$(date -u +%Y%m%d)"
  ;;
runners)
  export CARGO_TARGET_DIR=$Y/target
  CUR=$(git -C "$SRC" rev-parse HEAD)
  have() { [ -x "$Y/runners/$1/replay-runner" ]; }
  build() {  # sha: build its runner in the checkout itself (shared target dir: the second build is incremental)
    local t0; t0=$(now)
    bash "$ACTION/scripts/diff_build_runner.sh" "$SRC" "$1" "$Y/runners/$1"
    echo "::notice::yuma diff: built the runner of ${1:0:10} in $(( $(now) - t0 )) s"
  }
  trap 'git -C "$SRC" checkout -q -f "$CUR"' EXIT
  base_built=false; head_built=false
  if [ "$PREPARE" != true ]; then
    if have "$BASE_SHA"; then
      echo "prebuilt base runner: $(grep -h '^commit\|^build_seconds\|^built_at' "$Y/runners/$BASE_SHA/info.txt" 2>/dev/null | tr '\n' ' ')"
    elif [ -n "${RUNNER_URL:-}" ]; then
      mkdir -p "$Y/runners/$BASE_SHA"
      if curl -fsSL "${RUNNER_URL//\{ref\}/$BASE_SHA}" -o "$Y/runners/$BASE_SHA/replay-runner"; then
        chmod +x "$Y/runners/$BASE_SHA/replay-runner"; echo "prebuilt base runner downloaded"
      else rm -f "$Y/runners/$BASE_SHA/replay-runner"; fi
    fi
  fi
  # head first, in the checkout as it is; then base (if still missing) incrementally on the same target dir
  if have "$HEAD_SHA"; then echo "head runner already built"; else build "$HEAD_SHA"; head_built=true; fi
  if [ "$PREPARE" != true ] && ! have "$BASE_SHA"; then build "$BASE_SHA"; base_built=true; fi
  out base-built "$base_built"; out head-built "$head_built"
  ;;
diff)
  args=(--cache "$Y/cache" --subnets "${SUBNETS:-default}" --epochs "${EPOCHS:-1}" --max-age-hours "${MAX_AGE:-48}")
  if [ "$PREPARE" = true ]; then
    python3 -m yumareplay.diff "${args[@]}" --fetch-only > "$Y/out/fetch.json"
    out fetched "$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["fetched"])' "$Y/out/fetch.json")"
    exit 0
  fi
  t0=$(now); rc=0
  python3 -m yumareplay.diff "${args[@]}" --base-runner "$Y/runners/$BASE_SHA/replay-runner" --head-runner "$Y/runners/$HEAD_SHA/replay-runner" \
    --base-label "$BASE_NAME" --head-label "$HEAD_NAME" --md "$Y/out/yuma-diff.md" --json "$Y/out/yuma-diff.json" \
    | tee "$Y/out/yuma-diff.txt" || rc=$?
  [ "$rc" -eq 0 ] || { echo "::error::yuma diff failed (exit $rc)"; exit "$rc"; }
  cat "$Y/out/yuma-diff.md" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
  read -r changed fetched < <(python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); print(r["summary"]["uid_epochs_changed"], r["fetched_from_archive"])' "$Y/out/yuma-diff.json")
  out changed-uids "$changed"; out fetched "$fetched"
  out report-json "$Y/out/yuma-diff.json"; out comment-body "$Y/out/yuma-diff.md"
  echo "::notice::yuma diff: $changed UID-epochs change pay ($(( $(now) - t0 )) s, $fetched epochs read from the archive)"
  if [ "${FAIL_ON_CHANGE:-false}" = true ] && [ "$changed" != 0 ]; then
    echo "::error::yuma diff: $changed UID-epochs change incentive, dividends or payout (fail-on-change)"; exit 1
  fi
  ;;
*) echo "usage: diff_action.sh refs|runners|diff" >&2; exit 2 ;;
esac
