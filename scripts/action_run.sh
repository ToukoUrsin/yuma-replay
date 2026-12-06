#!/usr/bin/env bash
# Runs the GitHub Action's command, prints the human report, writes it to the job summary and sets the output.
set -uo pipefail
args=(--network "$YR_NET")
[ -n "$YR_OFFLINE" ] && args+=(--offline "$YR_OFFLINE")
case "$YR_CMD" in
  check)
    read -r -a nets <<< "$YR_NETUID"
    cmd=(check "${nets[@]}" --max-units "$YR_MAX_UNITS") ;;
  preflight)
    [ -n "$YR_VALIDATOR" ] || { echo "::error::preflight needs the validator input"; exit 2; }
    cmd=(preflight "$YR_NETUID" "$YR_VALIDATOR" --weights "$YR_WEIGHTS")
    [ -n "$YR_MIN_VTRUST" ] && cmd+=(--min-vtrust "$YR_MIN_VTRUST")
    [ -n "$YR_MAX_DROP" ] && cmd+=(--max-drop "$YR_MAX_DROP")
    [ -n "$YR_MAX_CLIPPED" ] && cmd+=(--max-clipped "$YR_MAX_CLIPPED") ;;
  *) echo "::error::command must be check or preflight, not $YR_CMD"; exit 2 ;;
esac
rep=$(mktemp)
yumareplay "${args[@]}" "${cmd[@]}" | tee "$rep"
code=${PIPESTATUS[0]}
if [ "$YR_CMD" = preflight ]; then   # one JSON report (indented): put it on one line
  json=$(yumareplay "${args[@]}" --json "${cmd[@]}" 2>/dev/null | python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin)))' 2>/dev/null)
else                                   # one JSON line per subnet: keep the last
  json=$(yumareplay "${args[@]}" --json "${cmd[@]}" 2>/dev/null | tail -n 1)
fi
{ echo "### Yuma Replay: $YR_CMD SN$YR_NETUID"; echo '```'; cat "$rep"; echo '```'; } >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
[ -n "${GITHUB_OUTPUT:-}" ] && { echo "result<<YR_EOF"; echo "$json"; echo "YR_EOF"; } >> "$GITHUB_OUTPUT"
[ "$code" -eq 1 ] && echo "::error::yumareplay $YR_CMD failed its threshold (see the report above)"
exit "$code"
