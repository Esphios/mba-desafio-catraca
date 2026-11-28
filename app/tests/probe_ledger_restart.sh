#!/usr/bin/env bash
# Run after bin/up in an isolated Compose project, with demo profile and scale 1.
set -Eeuo pipefail

: "${CAT_PROJECT:?Set CAT_PROJECT to the running isolated test stack}"
if [[ "$CAT_PROJECT" == catraca-demo ]]; then
    echo 'X04 requires an isolated stack.' >&2
    exit 2
fi
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
compose=(docker compose --project-name "$CAT_PROJECT" -f "$root/compose.yaml")
"${compose[@]}" exec -T worker python manage.py worker_health

ticket_id=$("${compose[@]}" exec -T web python manage.py shell --no-imports -c "
from datetime import timedelta
from accounts.access import require_organizer
from accounts.models import User
from catalog import services as catalog
from django.conf import settings
from django.utils.timezone import now
from ledger.services import PartnerBuyer, reserve

assert settings.CAT_PROFILE == 'demo' and settings.CAT_GATEWAY_SCALE == '1'
owner = require_organizer(User.objects.get(email='gestao.a@example.test'))
edit = catalog.EventEdit('X04 durable payment', 'Sala', now() + timedelta(days=1), 1, 1234)
event = catalog.create_event(owner, edit)
catalog.publish_event(owner, event.pk)
view = reserve(event.pk, PartnerBuyer('restart@example.test'), '0123456789010003')
assert view.status == 'pending' and catalog.public_detail(event.pk).available_seats == 0
print(view.id)
")

restore_worker() {
    "${compose[@]}" start worker >/dev/null
}
trap restore_worker EXIT
"${compose[@]}" kill -s SIGKILL worker
"${compose[@]}" exec -T -e "X04_TICKET=$ticket_id" web python manage.py shell --no-imports -c "
import os
from coredata.models import PaymentJob
from django.db.models.functions import Now

job = PaymentJob.objects.select_related('ticket').get(ticket_id=os.environ['X04_TICKET'])
assert (job.state, job.ticket.status, job.processed_at) == ('queued', 'pending', None)
assert PaymentJob.objects.filter(pk=job.pk, due_at__gt=Now()).exists()
print('X04 persisted pending ticket and queued job with worker stopped')
"
restore_worker
trap - EXIT

"${compose[@]}" exec -T -e "X04_TICKET=$ticket_id" web python manage.py shell --no-imports -c "
import os
from time import monotonic, sleep
from catalog.services import public_detail
from coredata.models import PaymentJob
from ledger.services import resolve_due

deadline = monotonic() + 40
while monotonic() < deadline:
    job = PaymentJob.objects.select_related('ticket').get(ticket_id=os.environ['X04_TICKET'])
    if job.state != 'queued':
        break
    sleep(0.1)
else:
    raise AssertionError('Worker did not settle the persisted job')
assert (job.state, job.ticket.status) == ('done', 'confirmed')
assert job.processed_at >= job.due_at
elapsed = (job.processed_at - job.ticket.created_at).total_seconds()
assert 30 <= elapsed <= 40
assert public_detail(job.ticket.event_id).available_seats == 0
processed = job.processed_at
assert resolve_due(job.pk) == 'ignored'
job.refresh_from_db()
assert job.processed_at == processed and job.ticket.status == 'confirmed'
print(f'X04 confirmed after restart in {elapsed:.3f}s; replay preserved processed_at')
"
"${compose[@]}" exec -T worker python manage.py worker_health
