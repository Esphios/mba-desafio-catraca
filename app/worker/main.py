import logging
import os
import signal
from threading import Event
from time import monotonic

import django
from django.conf import settings
from django.db import DatabaseError, close_old_connections

logger = logging.getLogger(__name__)


def worker_command(worker_id: str, stop: Event) -> int:
    from coredata.models import WorkerHeartbeat
    from ledger.services import EventBusy, LedgerStorageError, due_job_routes, try_resolve_due

    next_heartbeat = 0.0
    backoff = 0.1
    deferred_until = {}
    try:
        while not stop.is_set():
            failed = False
            try:
                if monotonic() >= next_heartbeat:
                    close_old_connections()
                    WorkerHeartbeat.objects.update_or_create(worker_id=worker_id)
                    next_heartbeat = monotonic() + 1
                now = monotonic()
                deferred_until = {
                    event: until for event, until in deferred_until.items() if until > now
                }
                jobs = due_job_routes(deferred_until.keys())
                for job_id, event_id in jobs:
                    if stop.is_set():
                        break
                    if event_id in deferred_until:
                        continue
                    try:
                        try_resolve_due(job_id)
                    except EventBusy:
                        # Exclude the entire event on the next scan, even if it fills a batch.
                        deferred_until[event_id] = monotonic() + 0.25
                    except (DatabaseError, LedgerStorageError):
                        failed = True
            except DatabaseError:
                failed = True
            if failed:
                logger.warning('Payment worker encountered a database error.')
                close_old_connections()
                stop.wait(backoff)
                backoff = min(1.0, backoff * 2)
            else:
                backoff = 0.1
                if not jobs:
                    stop.wait(0.1)
    finally:
        close_old_connections()
    return 0


def main() -> int:
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    django.setup()
    stop = Event()

    def request_stop(_signum, _frame):
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    return worker_command(settings.CAT_WORKER_ID, stop)


if __name__ == '__main__':
    raise SystemExit(main())
