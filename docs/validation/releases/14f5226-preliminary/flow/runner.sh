#!/usr/bin/env bash
set -Eeuo pipefail
if (($# != 2)); then exit 2; fi
checkout=$1
evidence=$2
cd "$checkout"
test -z "$(git status --porcelain)"
test "$(git rev-parse --is-shallow-repository)" = false
mkdir "$evidence"
export CAT_PROJECT=catraca-w6-integration-$$ CAT_PORT=18104 CAT_PROFILE=demo CAT_GATEWAY_SCALE=1 CAT_PARTNER_KEY=local-passgate-26
compose=(docker compose -f "$checkout/compose.yaml" --project-name "$CAT_PROJECT")
image="$CAT_PROJECT-browser"
cleanup() {
  local result=$?
  "${compose[@]}" down --volumes --remove-orphans >"$evidence/cleanup.log" 2>&1 || result=1
  printf 'Integration exit=%s. Evidence: %s\n' "$result" "$evidence"
  exit "$result"
}
trap cleanup EXIT
{ git rev-parse HEAD; date -u +%FT%TZ; git status --porcelain; printf 'project=%s\nport=%s\n' "$CAT_PROJECT" "$CAT_PORT"; } >"$evidence/provenance.log"
bash bin/up >"$evidence/01-up.log" 2>&1
docker build --target browser -t "$image" . >"$evidence/browser-build.log" 2>&1
browser_probe() {
  local output=$1; shift
  docker run --rm --network "container:$("${compose[@]}" ps -q web)" \
    -v "$checkout:/workspace:ro" -v "$evidence:/evidence" "$image" \
    python /workspace/scripts/browser_release_probe.py \
    --web http://127.0.0.1:8000 --api http://127.0.0.1:8000 \
    --key "$CAT_PARTNER_KEY" --evidence "/evidence/$output" "$@"
}
browser_probe browser --integrated 2>&1 | tee "$evidence/02-16-and-X14-X16.log"
bash bin/gates >"$evidence/17-gates.log" 2>&1
bash bin/down >"$evidence/17-down.log" 2>&1
test -z "$("${compose[@]}" ps -aq)"
if { exec 3<>"/dev/tcp/127.0.0.1/$CAT_PORT"; } 2>/dev/null; then exit 1; fi
bash bin/up >"$evidence/17-restart.log" 2>&1
browser_probe seed-restart --verify-seeds 2>&1 | tee "$evidence/17-seed-login.log"
