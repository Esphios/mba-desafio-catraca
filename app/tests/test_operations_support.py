from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from queue import Queue
from threading import Event as ThreadEvent
from time import monotonic, sleep
from types import ModuleType
from uuid import uuid4

from catalog.urls import build_catalog_patterns
from coredata.models import Ticket
from django.db import connection
from django.test import override_settings
from django.urls import include, path


@contextmanager
def operation_hooks():
    with override_settings(
        MANAGEMENT_PROVIDER='operations.management.management_snapshot',
        MANAGEMENT_PARTIAL='operations.views.MANAGEMENT_PARTIAL',
        MANAGEMENT_OPERATIONS_URLCONF='operations.urls',
    ):
        routes = ModuleType('operations_test_routes')
        routes.urlpatterns = [
            path('conta/', include('accounts.urls')),
            path('', include((build_catalog_patterns(), 'catalog'))),
        ]
        with override_settings(ROOT_URLCONF=routes):
            yield


def make_ticket(event, status, **changes):
    fields = {
        'event': event,
        'status': status,
        'code': uuid4().hex[:12].upper(),
        'channel': Ticket.Channel.PARTNER,
        'buyer_email': 'buyer@example.test',
        'price_cents': event.price_cents,
    }
    return Ticket.objects.create(**(fields | changes))


def observed_event_race(first, second):
    """Hold the first operation's real event lock until PostgreSQL shows the second waiting."""
    locked = Queue()
    release = ThreadEvent()

    def pause(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if 'FROM "coredata_event"' in sql and 'FOR UPDATE' in sql:
            locked.put(connection.connection.info.backend_pid)
            if not release.wait(12):
                raise AssertionError('Event lock holder timed out')
        return result

    def execute_first():
        try:
            with connection.execute_wrapper(pause):
                return first()
        finally:
            connection.close()

    def execute_second():
        try:
            return second()
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(execute_first)
        try:
            holder_pid = locked.get(timeout=8)
            waiter = pool.submit(execute_second)
            deadline = monotonic() + 6
            with connection.cursor() as cursor:
                while monotonic() < deadline:
                    if waiter.done():
                        raise AssertionError('Contender completed before release of event lock')
                    cursor.execute(
                        'SELECT query FROM pg_stat_activity WHERE %s = ANY(pg_blocking_pids(pid))',
                        [holder_pid],
                    )
                    if any(
                        'FROM "coredata_event"' in sql and 'FOR UPDATE' in sql for (sql,) in cursor
                    ):
                        break
                    sleep(0.01)
                else:
                    raise AssertionError('PostgreSQL did not observe the competing event lock')
        finally:
            release.set()
    return holder, waiter
