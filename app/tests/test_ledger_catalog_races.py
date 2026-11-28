from concurrent.futures import ThreadPoolExecutor
from functools import partial
from queue import Queue
from threading import Event as ThreadEvent
from time import monotonic, sleep

from accounts.access import require_organizer
from catalog import services as catalog
from coredata.models import Event, PaymentJob
from django.db import connection
from django.test import TransactionTestCase
from ledger import services

from tests.fixtures import fixture_factory


class ReservationEditRaceTests(TransactionTestCase):
    def reserve(self, event):
        return services.reserve(
            event.pk, services.PartnerBuyer('race@example.test'), '0123456789010001'
        )

    def edit(self, event, capacity, price):
        return catalog.edit_event(
            require_organizer(event.owner),
            event.pk,
            catalog.EventEdit(event.name, event.venue, event.starts_at, capacity, price),
        )

    def race(self, first, second):
        locked = ThreadEvent()
        release = ThreadEvent()
        pids = Queue()

        def pause_after_event_lock(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if 'FROM "coredata_event"' in sql and 'FOR UPDATE' in sql:
                locked.set()
                if not release.wait(10):
                    raise AssertionError('First transaction was not released')
            return result

        def run(operation, hold=False):
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    pids.put(cursor.fetchone()[0])
                if hold:
                    with connection.execute_wrapper(pause_after_event_lock):
                        return operation()
                return operation()
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as workers:
            holder = workers.submit(run, first, True)
            try:
                blocker = pids.get(timeout=10)
                self.assertTrue(locked.wait(5), 'First command did not lock the event')
                waiter = workers.submit(run, second)
                blocked = pids.get(timeout=10)
                deadline = monotonic() + 5
                with connection.cursor() as cursor:
                    while monotonic() < deadline and not waiter.done():
                        cursor.execute(
                            'SELECT %s = ANY(pg_blocking_pids(pid)), query '
                            'FROM pg_stat_activity WHERE pid = %s',
                            [blocker, blocked],
                        )
                        waiting, sql = cursor.fetchone()
                        if waiting:
                            self.assertIn('FROM "coredata_event"', sql)
                            self.assertIn('FOR UPDATE', sql)
                            break
                        sleep(0.01)
                    else:
                        self.fail('Second command did not wait for the first event row lock')
            finally:
                release.set()
        return holder.result(), waiter

    def assert_inventory(self, event, capacity, occupied):
        event.refresh_from_db()
        self.assertEqual(event.capacity, capacity)
        self.assertEqual(catalog.occupied_count(event.pk), occupied)
        self.assertEqual(event.tickets.count(), occupied)
        self.assertEqual(PaymentJob.objects.filter(ticket__event=event).count(), occupied)
        self.assertEqual(catalog.public_detail(event.pk).available_seats, capacity - occupied)

    def test_x05_price_edit_and_reservation_in_both_commit_orders(self):
        for edit_first in (False, True):
            with self.subTest(edit_first=edit_first):
                event = fixture_factory(
                    'event', status=Event.Status.PUBLISHED, capacity=3, price_cents=1000
                )
                historical = self.reserve(event)
                reserve = partial(self.reserve, event)
                edit = partial(self.edit, event, 3, 2000)
                if edit_first:
                    _, waiting = self.race(edit, reserve)
                    raced = waiting.result()
                    raced_price = 2000
                else:
                    raced, waiting = self.race(reserve, edit)
                    waiting.result()
                    raced_price = 1000
                latest = self.reserve(event)
                self.assertEqual(
                    (historical.price_cents, raced.price_cents, latest.price_cents),
                    (1000, raced_price, 2000),
                )
                self.assertEqual(
                    dict(event.tickets.values_list('pk', 'price_cents')),
                    {historical.id: 1000, raced.id: raced_price, latest.id: 2000},
                )
                self.assert_inventory(event, 3, 3)
                self.assertEqual(event.price_cents, 2000)

    def test_x05_capacity_reduction_and_last_seat_in_both_commit_orders(self):
        for edit_first in (False, True):
            with self.subTest(edit_first=edit_first):
                event = fixture_factory('event', status=Event.Status.PUBLISHED, capacity=2)
                self.reserve(event)
                reserve = partial(self.reserve, event)
                reduce = partial(self.edit, event, 1, event.price_cents)
                if edit_first:
                    _, waiting = self.race(reduce, reserve)
                    with self.assertRaises(services.LedgerError) as error:
                        waiting.result()
                    self.assertEqual(error.exception.code, 'sold_out')
                    self.assert_inventory(event, 1, 1)
                else:
                    view, waiting = self.race(reserve, reduce)
                    self.assertEqual(view.status, 'pending')
                    with self.assertRaises(catalog.CapacityBelowOccupied):
                        waiting.result()
                    self.assert_inventory(event, 2, 2)
