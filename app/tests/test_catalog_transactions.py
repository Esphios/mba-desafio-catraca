from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from queue import Queue
from threading import Event as ThreadEvent
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

from accounts.access import Unauthenticated, require_organizer
from catalog import services
from catalog.forms import EventEditForm
from catalog.services import EventEdit, InvalidEventInput
from coredata.models import Event, Ticket
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext

from tests.fixtures import fixture_factory

NOW = datetime(2030, 5, 15, 18, 30, tzinfo=UTC)
FUTURE = NOW + timedelta(days=1)


class EventTransactionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organizer = fixture_factory('organizer')
        cls.other_organizer = fixture_factory('organizer')

    def setUp(self):
        self.actor = require_organizer(self.organizer)
        self.clock = self.enterContext(patch('catraca_platform.clock.clock_now', return_value=NOW))
        self.event = fixture_factory(
            'event', owner=self.organizer, capacity=10, price_cents=10_000, starts_at=FUTURE
        )
        self.edit = EventEdit(' Feira nova ', ' Outra sala ', FUTURE, 1, 15_000)

    def add_ticket(self, event, status, suffix):
        return Ticket.objects.create(
            event=event,
            channel=Ticket.Channel.PARTNER,
            buyer_email=f'fixture-{suffix}@example.test',
            code=f'EXAMPLE{suffix:05d}',
            price_cents=10_000,
            status=status,
        )

    def event_state(self):
        return Event.objects.values().get(pk=self.event.pk)

    def test_a11_capacity_cannot_drop_below_pending_and_confirmed(self):
        services.publish_event(self.actor, self.event.pk)
        for suffix, status in enumerate(
            (Ticket.Status.PENDING, Ticket.Status.CONFIRMED, Ticket.Status.DECLINED)
        ):
            self.add_ticket(self.event, status, suffix)

        original = self.event_state()
        with self.assertRaises(services.CapacityBelowOccupied):
            services.edit_event(self.actor, self.event.pk, self.edit)
        self.assertEqual(self.event_state(), original)

        for capacity in (2, 3):
            with self.subTest(capacity=capacity), CaptureQueriesContext(connection) as queries:
                changed = services.edit_event(
                    self.actor, self.event.pk, replace(self.edit, capacity=capacity)
                )
            self.assertEqual(changed.capacity, capacity)
            self.assertEqual(changed.price_cents, 15_000)
            select_sql = [q['sql'].upper() for q in queries if q['sql'].startswith('SELECT')]
            self.assertEqual(len(select_sql), 2)
            self.assertIn('FOR UPDATE', select_sql[0])
            self.assertIn('COUNT(', select_sql[1])

        self.event.refresh_from_db()
        self.assertEqual((self.event.capacity, self.event.price_cents), (3, 15_000))
        self.assertEqual((self.event.name, self.event.venue), ('Feira nova', 'Outra sala'))
        self.assertEqual(self.event.owner_id, self.organizer.pk)
        self.assertEqual(self.event.status, Event.Status.PUBLISHED)
        self.assertEqual(self.event.published_at, NOW)
        self.assertEqual(
            list(self.event.tickets.order_by('code').values_list('price_cents', flat=True)),
            [10_000, 10_000, 10_000],
        )

    def test_a12_cancelled_event_cannot_be_edited_or_published(self):
        Event.objects.filter(pk=self.event.pk).update(
            status=Event.Status.CANCELLED, published_at=NOW - timedelta(days=1), cancelled_at=NOW
        )
        original = self.event_state()

        with self.assertRaises(services.EventClosed):
            services.edit_event(self.actor, self.event.pk, self.edit)
        with self.assertRaises(services.EventClosed):
            services.publish_event(self.actor, self.event.pk)
        self.assertEqual(self.event_state(), original)
        self.assertIsNone(services.public_detail(self.event.pk))

    def test_public_reads_include_only_published_events_in_one_query(self):
        published = fixture_factory(
            'event',
            owner=self.other_organizer,
            name='Feira publicada',
            venue='Galpão',
            status=Event.Status.PUBLISHED,
            capacity=2,
            price_cents=15_000,
            starts_at=NOW - timedelta(days=1),
        )
        empty = fixture_factory(
            'event', owner=self.organizer, status=Event.Status.PUBLISHED, starts_at=FUTURE
        )
        cancelled = fixture_factory('event', status=Event.Status.CANCELLED)
        for suffix, status in enumerate(Ticket.Status.values):
            self.add_ticket(published, status, suffix)

        with self.assertNumQueries(1):
            catalog = services.public_catalog()
        self.assertEqual(
            [(e.id, e.available_seats) for e in catalog],
            [
                (str(published.pk), 0),
                (str(empty.pk), 10),
            ],
        )

        with self.assertNumQueries(1):
            detail = services.public_detail(published.pk)
        self.assertEqual(detail, catalog[0])
        self.assertEqual(
            (detail.name, detail.venue, detail.starts_at, detail.price_cents),
            ('Feira publicada', 'Galpão', published.starts_at, 15_000),
        )
        for hidden in (self.event.pk, cancelled.pk, uuid4()):
            with self.subTest(event_id=hidden), self.assertNumQueries(1):
                self.assertIsNone(services.public_detail(hidden))

    def test_publication_sets_timestamp_once(self):
        self.assertIsNone(services.public_detail(self.event.pk))
        services.publish_event(self.actor, self.event.pk)
        original = self.event_state()
        self.assertEqual(original['status'], Event.Status.PUBLISHED)
        self.assertEqual(original['published_at'], NOW)
        self.assertEqual(services.public_detail(self.event.pk).id, str(self.event.pk))

        self.clock.return_value = NOW + timedelta(hours=1)
        with CaptureQueriesContext(connection) as queries:
            services.publish_event(self.actor, self.event.pk)
        self.assertFalse(any(q['sql'].startswith('UPDATE') for q in queries))
        self.assertEqual(self.event_state(), original)

    def test_event_guard_scopes_owner_and_rolls_back_its_body(self):
        other_actor = require_organizer(self.other_organizer)
        original = self.event_state()
        for event_id, actor in ((self.event.pk, other_actor), (uuid4(), self.actor)):
            with (
                self.subTest(event_id=event_id),
                self.assertRaises(services.EventNotFound),
                services.event_guard(event_id, actor),
            ):
                self.fail('The guard exposed a missing or foreign event')

        with (
            self.assertRaisesRegex(RuntimeError, 'rollback'),
            services.event_guard(self.event.pk) as locked,
        ):
            locked.capacity = 1
            locked.save(update_fields=['capacity'])
            raise RuntimeError('rollback')
        self.assertEqual(self.event_state(), original)

    def test_organizer_commands_reject_missing_actor_without_mutating(self):
        original = self.event_state()
        for command, args in (
            (services.edit_event, (self.edit,)),
            (services.publish_event, ()),
        ):
            with self.subTest(command=command.__name__):
                with self.assertRaises(Unauthenticated):
                    command(None, self.event.pk, *args)
                self.assertEqual(self.event_state(), original)

    def test_a31_rejects_invalid_dto_without_partial_write(self):
        original = self.event_state()
        cases = (
            ('name', ' '),
            ('venue', ''),
            ('starts_at', NOW - timedelta(days=1)),
            ('starts_at', NOW),
            ('starts_at', FUTURE.replace(tzinfo=None)),
            ('starts_at', 'invalid'),
            ('capacity', 0),
            ('capacity', 1.5),
            ('capacity', True),
            ('capacity', 2**31),
            ('price_cents', 0),
            ('price_cents', 1.001),
            ('price_cents', 2**53),
        )
        for field, value in cases:
            with self.subTest(field=field, value=value):
                with self.assertRaises(InvalidEventInput) as raised:
                    services.edit_event(
                        self.actor, self.event.pk, replace(self.edit, **{field: value})
                    )
                self.assertIn(field, raised.exception.error_dict)
                self.assertEqual(self.event_state(), original)

    def test_a31_persists_exact_minimum_and_maximum_money_from_form(self):
        for capacity, price, expected in (
            ('1', '0.01', (1, 1)),
            ('2147483647', '90071992547409,91', (2147483647, 9007199254740991)),
        ):
            with self.subTest(capacity=capacity, price=price):
                form = EventEditForm(
                    {
                        'name': 'Feira nova',
                        'venue': 'Galpão',
                        'starts_at': FUTURE.isoformat(),
                        'capacity': capacity,
                        'price': price,
                    }
                )
                self.assertTrue(form.is_valid(), form.errors)
                services.edit_event(self.actor, self.event.pk, form.to_event_edit())
                self.event.refresh_from_db()
                self.assertEqual((self.event.capacity, self.event.price_cents), expected)


class EventLockClockTests(TransactionTestCase):
    def test_a31_rechecks_start_after_waiting_for_real_event_lock(self):
        event = fixture_factory('event')
        actor = require_organizer(event.owner)
        proposed_start = NOW + timedelta(seconds=1)
        edit = EventEdit('Nome novo', 'Outro local', proposed_start, 3, 15_000)
        original = Event.objects.values().get(pk=event.pk)
        editor_pid = Queue()
        start_elapsed = ThreadEvent()

        def read_clock():
            return proposed_start if start_elapsed.is_set() else NOW

        def edit_from_second_connection():
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    editor_pid.put(cursor.fetchone()[0])
                services.edit_event(actor, event.pk, edit)
            finally:
                connection.close()

        with (
            patch('catraca_platform.clock.clock_now', side_effect=read_clock),
            ThreadPoolExecutor(max_workers=1) as executor,
        ):
            with transaction.atomic():
                Event.objects.select_for_update().get(pk=event.pk)
                future = executor.submit(edit_from_second_connection)
                blocked_pid = editor_pid.get(timeout=10)
                self.assert_event_lock_wait(blocked_pid, future)
                start_elapsed.set()

            with self.assertRaises(InvalidEventInput) as raised:
                future.result(timeout=10)
            self.assertIn('starts_at', raised.exception.error_dict)

        self.assertEqual(Event.objects.values().get(pk=event.pk), original)

    def assert_event_lock_wait(self, blocked_pid, future):
        deadline = monotonic() + 10
        with connection.cursor() as cursor:
            while monotonic() < deadline and not future.done():
                cursor.execute('SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))', [blocked_pid])
                if cursor.fetchone()[0]:
                    return
        if future.done():
            future.result()
        self.fail('The editor did not wait on the PostgreSQL event lock')
