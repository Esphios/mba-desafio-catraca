from concurrent.futures import ThreadPoolExecutor
from threading import Event as ThreadEvent

from accounts.access import Unauthenticated, WrongRole, require_organizer, require_participant
from catalog.services import EventEdit, EventNotFound, edit_event, event_guard
from catraca_platform.clock import clock_now
from coredata.models import MAX_PRICE_CENTS, Event, Ticket
from django.db import connection
from django.test import Client, TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from operations.management import InventoryInvariantError, management_snapshot
from operations.services import admit, cancel_event

from tests.fixtures import fixture_factory
from tests.test_operations_support import make_ticket, operation_hooks


class ManagementTests(TestCase):
    def setUp(self):
        self.enterContext(operation_hooks())
        self.event = fixture_factory('event', status=Event.Status.PUBLISHED, capacity=3)
        self.actor = require_organizer(self.event.owner)
        self.client.force_login(self.event.owner)
        self.url = f'/gestao/eventos/{self.event.pk}/'

    def assert_dashboard(self, expected):
        with CaptureQueriesContext(connection) as queries:
            page = self.client.get(self.url)
        aggregate_queries = [query['sql'] for query in queries if 'coredata_' in query['sql']]
        self.assertEqual(len(aggregate_queries), 1)
        self.assertIn('coredata_event', aggregate_queries[0])
        self.assertIn('coredata_ticket', aggregate_queries[0])
        for metric, value in zip(
            ('confirmed', 'pending', 'checkins', 'available', 'revenue', 'refunded'),
            expected,
            strict=True,
        ):
            self.assertContains(
                page, f'<dd data-testid="metric-{metric}">{value}</dd>', html=True, count=1
            )

    def test_a27_empty_dashboard_in_event_management(self):
        self.assert_dashboard((0, 0, 0, 3, 'R$ 0,00', 0))

    def test_a27_mixed_channels_and_frozen_prices_before_and_after_cancellation(self):
        participant = fixture_factory('participant')
        used = make_ticket(self.event, 'confirmed', price_cents=10_000, checked_in_at=clock_now())
        make_ticket(self.event, 'confirmed', price_cents=15_000)
        make_ticket(
            self.event, 'confirmed', price_cents=10_000, channel='web', participant=participant
        )
        make_ticket(self.event, 'declined', price_cents=30_000)
        make_ticket(fixture_factory('event'), 'refunded')
        self.assert_dashboard((3, 0, 1, 0, 'R$ 350,00', 0))
        self.client.post(self.url + 'cancelar/')
        self.assert_dashboard((0, 0, 0, 0, 'R$ 0,00', 3))
        used.refresh_from_db()
        self.assertIsNotNone(used.checked_in_at)

    def test_a27_revenue_larger_than_signed_bigint_keeps_exact_cents(self):
        self.event.capacity = 1025
        self.event.save(update_fields=['capacity'])
        Ticket.objects.bulk_create(
            [
                Ticket(
                    event=self.event,
                    code=f'T{i:011d}',
                    status='confirmed',
                    price_cents=MAX_PRICE_CENTS,
                    channel='partner',
                    buyer_email='totals@example.test',
                )
                for i in range(1025)
            ]
        )
        with self.assertNumQueries(1):
            snap = management_snapshot(self.actor, self.event.pk)
        self.assertEqual(snap.metrics.revenue_cents, 9_232_379_236_109_515_775)
        self.assertEqual(snap.metrics.revenue_display, 'R$ 92323792361095157,75')

    def test_a28_snapshot_and_full_management_require_organizer_ownership(self):
        other = fixture_factory('organizer')
        participant = fixture_factory('participant')
        for actor, error in (
            (None, Unauthenticated),
            (require_participant(participant), WrongRole),
            (require_organizer(other), EventNotFound),
        ):
            with self.assertRaises(error):
                management_snapshot(actor, self.event.pk)
        for user, status in ((None, 302), (participant, 403), (other, 404)):
            client = Client()
            if user:
                client.force_login(user)
            response = client.get(self.url)
            self.assertEqual(response.status_code, status)
            self.assertNotIn(b'metric-', response.content)
            self.assertNotIn(self.event.name.encode(), response.content)

    def test_a35_oversold_and_cancelled_with_occupants_surface_invariant(self):
        self.event.capacity = 1
        self.event.save(update_fields=['capacity'])
        make_ticket(self.event, 'pending')
        make_ticket(self.event, 'confirmed')
        with self.assertRaises(InventoryInvariantError):
            management_snapshot(self.actor, self.event.pk)
        Event.objects.filter(pk=self.event.pk).update(status='cancelled', capacity=2)
        with self.assertRaises(InventoryInvariantError):
            management_snapshot(self.actor, self.event.pk)


class SnapshotRaceTests(TransactionTestCase):
    def test_a35_read_spanning_edit_and_cancel_observes_only_complete_snapshots(self):
        event = fixture_factory(
            'event', status=Event.Status.PUBLISHED, capacity=3, price_cents=1000
        )
        actor = require_organizer(event.owner)
        ticket = make_ticket(event, 'confirmed')
        make_ticket(event, 'pending')

        def snapshot():
            view = management_snapshot(actor, event.pk)
            m = view.metrics
            return (
                view.status,
                view.capacity,
                view.price_cents,
                m.confirmed,
                m.pending,
                m.checkins,
                m.available,
                m.revenue_cents,
                m.refunded,
            )

        def edit_and_admit():
            with event_guard(event.pk, actor):
                edit_event(
                    actor, event.pk, EventEdit(event.name, event.venue, event.starts_at, 5, 2000)
                )
                admit(actor, event.pk, ticket.code)

        def read_across_commit(mutate, before, after):
            selected, committed = ThreadEvent(), ThreadEvent()

            def pause_after_read(execute, sql, params, many, context):
                result = execute(sql, params, many, context)
                if 'coredata_' in sql and not selected.is_set():
                    selected.set()
                    if not committed.wait(8):
                        raise AssertionError('Writer did not commit while the snapshot was open')
                return result

            def read():
                try:
                    with connection.execute_wrapper(pause_after_read):
                        return snapshot()
                finally:
                    connection.close()

            with ThreadPoolExecutor(max_workers=1) as pool:
                reader = pool.submit(read)
                try:
                    self.assertTrue(selected.wait(5))
                    mutate()
                finally:
                    committed.set()
                self.assertEqual(reader.result(), before)
            self.assertEqual(snapshot(), after)

        initial = ('published', 3, 1000, 1, 1, 0, 1, 1000, 0)
        edited = ('published', 5, 2000, 1, 1, 1, 3, 1000, 0)
        cancelled = ('cancelled', 5, 2000, 0, 0, 0, 0, 0, 1)
        read_across_commit(edit_and_admit, initial, edited)
        read_across_commit(lambda: cancel_event(actor, event.pk), edited, cancelled)
        print(f'A35 event={event.pk} snapshots={initial}, {edited}, {cancelled}')
