#!/usr/bin/env bash
# Runs the GitHub Action's script (scripts/action_run.sh) the way action.yml does, for the three jobs in
# docs/yuma-replay-workflow.yml, and prints each job summary. Usage: scripts/action_selftest.sh
set -u
cd "$(dirname "$0")/.."
export YR_NET=finney YR_OFFLINE= YR_MAX_UNITS=0 YR_WEIGHTS=current YR_MIN_VTRUST= YR_MAX_DROP= YR_MAX_CLIPPED= YR_VALIDATOR=
t=$(mktemp -d)
job() { echo "== job: $1"; shift; GITHUB_STEP_SUMMARY=$t/summary GITHUB_OUTPUT=$t/out env "$@" bash scripts/action_run.sh; echo "== exit $?"; echo "== outputs.result: $(sed -n 2p $t/out | head -c 300)"; rm -f $t/summary $t/out; echo; }
date -u +"run at %Y-%m-%dT%H:%M:%SZ"
job replay-live YR_CMD=check YR_NETUID="18 64"
job preflight-pass YR_CMD=preflight YR_NETUID=13 YR_VALIDATOR=3 YR_MIN_VTRUST=0.5
job preflight-blocks-a-bad-row YR_CMD=preflight YR_NETUID=13 YR_VALIDATOR=3 YR_WEIGHTS='{"10": 1}' YR_MAX_DROP=0.05 YR_OFFLINE=data/epochs/13.json
