#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$root"

: "${CAT_PROJECT:?Set CAT_PROJECT to the isolated F05 browser stack.}"
if [[ $CAT_PROJECT == catraca-demo ]]; then
  echo 'Use an isolated stack for the synthetic browser fixtures.' >&2
  exit 2
fi
compose=(docker compose --project-name "$CAT_PROJECT")
web=$("${compose[@]}" ps -q web)
if [[ -z $web ]]; then
  echo 'The isolated stack must be running before the probe.' >&2
  exit 2
fi
image=${CAT_F05_BROWSER_IMAGE:-catraca-w5-browser:1.65.2}
evidence=${1:-$(mktemp -d /tmp/catraca-f05-browser.XXXXXXXX)}
mkdir -p -- "$evidence"
evidence=$(cd -- "$evidence" && pwd)

export CAT_F05_PROBE_PASSWORD
CAT_F05_PROBE_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')
"${compose[@]}" exec -T -e CAT_F05_PROBE_PASSWORD web \
  python manage.py shell --no-imports -c \
  'import json, os; from tests.probe_participant_data import prepare; print(json.dumps(prepare(os.environ["CAT_F05_PROBE_PASSWORD"])))' \
  > "$evidence/fixtures.json"

docker run --rm --network "container:$web" --env CAT_F05_PROBE_PASSWORD \
  --mount "type=bind,src=$root/app/tests,dst=/probe,readonly" \
  --mount "type=bind,src=$evidence,dst=/evidence" \
  "$image" python /probe/probe_participant_browser.py | tee "$evidence/browser.log"

{
  printf 'from tests.probe_participant_data import verify\nfixture = '
  cat "$evidence/fixtures.json"
  printf '\nobserved = '
  cat "$evidence/observed.json"
  printf '\nverify(fixture, observed)\n'
} | "${compose[@]}" exec -T web \
  python manage.py shell --no-imports | tee "$evidence/postgres.log"

"${compose[@]}" logs --no-color web | python3 -c '
import sys

cards = ("3333333333330001", "3333333333330003", "3333333333330004")
matches = sum(any(card in line for card in cards) for line in sys.stdin)
if matches:
    sys.exit("The raw test card appeared in the web log.")
print("Web logs: no test card was present.")
' | tee "$evidence/card-log-check.txt"
echo "Probe F05 verified. Evidence: $evidence"
