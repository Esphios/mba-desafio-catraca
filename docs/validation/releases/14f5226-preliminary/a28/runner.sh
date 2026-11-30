#!/usr/bin/env bash
set -Eeuo pipefail
if (($# != 2)); then exit 2; fi
checkout=$1
evidence=$2
cd "$checkout"
test -z "$(git status --porcelain)"
mkdir "$evidence"
{ git rev-parse HEAD; date -u +%FT%TZ; git status --porcelain; } >"$evidence/provenance.log"
project=catraca-w6-a28-default-$$
compose=(docker compose -f "$checkout/compose.yaml" --project-name "$project")
image="$project-browser"
cleanup() {
  local result=$?
  "${compose[@]}" down --volumes --remove-orphans >"$evidence/cleanup.log" 2>&1 || result=1
  exit "$result"
}
trap cleanup EXIT
"${compose[@]}" up --wait db >"$evidence/postgres.log" 2>&1
docker build --target browser -t "$image" . >"$evidence/browser-build.log" 2>&1
docker run --rm -i --network "${project}_default" \
  -e CAT_DB_HOST=db -e CAT_DB_USER=catraca_bootstrap -e CAT_DB_PASSWORD=local-bootstrap-only \
  -e CAT_PROFILE=test -e CAT_GATEWAY_SCALE=1 -e CAT_BROWSER_ARTIFACTS=/evidence \
  -v "$checkout:/workspace:ro" -w /workspace/app -v "$evidence:/evidence" "$image" python manage.py shell -i python >"$evidence/chromium.log" 2>&1 <<'PY'
from contextlib import nullcontext
from django.conf import settings
from django.core.management import call_command
from tests import probe_operations_browser as probe

wired = (settings.ROOT_URLCONF, settings.MANAGEMENT_PROVIDER, settings.MANAGEMENT_PARTIAL, settings.MANAGEMENT_OPERATIONS_URLCONF)
assert wired == ('config.urls', 'operations.management.management_snapshot', 'operations.views.MANAGEMENT_PARTIAL', 'operations.urls'), wired
print('Default project wiring:', wired, flush=True)
probe.operation_hooks = nullcontext
call_command('test', 'tests.probe_operations_browser', verbosity=2)
PY
test -e "$evidence/owner-admitted.png" && test -e "$evidence/owner-cancelled.png"
printf 'PASS A28 on defaults %s\n' "$(git rev-parse HEAD)"
