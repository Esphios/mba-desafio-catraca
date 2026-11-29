from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from threading import Barrier
from time import monotonic
from unittest.mock import patch
from uuid import UUID, uuid4

from accounts.access import WrongRole, require_organizer, require_participant
from catalog import services as catalog
from coredata.models import Event, PaymentJob, Ticket
from django.db import OperationalError, connection, transaction
from django.test import TransactionTestCase, override_settings
from ledger import services

from tests.fixtures import fixture_factory

CARD = '0123456789010001'
PARTNER = services.PartnerBuyer(' Straße@Example.Test ')


class ReservationTests(TransactionTestCase):
    def setUp(self):
        self.event = fixture_factory('event', status=Event.Status.PUBLISHED)

    def reserve(self, buyer=PARTNER, card=CARD):
        return services.reserve(self.event.pk, buyer, card)

    def assert_totals(self, count):
        self.assertEqual(Ticket.objects.count(), count)
        self.assertEqual(PaymentJob.objects.count(), count)

    def test_a13_two_channels_return_committed_pending_snapshots(self):
        participant = fixture_factory('participant', email='strasse@example.test')
        Event.objects.filter(pk=self.event.pk).update(capacity=2)
        start = monotonic()
        first = self.reserve(services.WebBuyer(participant.pk, participant.email))
        self.assertLess(monotonic() - start, 2)
        second = self.reserve()
        for view in (first, second):
            self.assertIsInstance(view.id, UUID)
            self.assertRegex(view.code, r'\A[A-Z0-9]{12}\Z')
            self.assertEqual(
                (view.status, view.checked_in, view.price_cents), ('pending', False, 1000)
            )
            self.assertEqual(view.event_name, self.event.name)
            job = PaymentJob.objects.get(ticket_id=view.id)
            self.assertEqual(
                (job.outcome, job.state, job.processed_at), ('approved', 'queued', None)
            )
        self.assertNotEqual(first.id, second.id)
        self.assertNotEqual(first.code, second.code)
        self.assert_totals(2)
        self.assertEqual(catalog.public_detail(self.event.pk).available_seats, 0)
        self.assertEqual(
            set(Ticket.objects.values_list('channel', 'buyer_email', 'participant_id')),
            {('web', participant.email, participant.pk), ('partner', participant.email, None)},
        )
        self.assertEqual(services.read_ticket(first.id), first)
        self.assertEqual(services.read_ticket(second.id), second)
        self.assertIsNone(services.read_ticket(uuid4()))
        with self.assertNumQueries(1):
            self.assertEqual(
                services.list_participant_tickets(require_participant(participant)), [first]
            )
        with self.assertRaises(WrongRole):
            services.list_participant_tickets(require_organizer(self.event.owner))

    def test_a13_result_is_pending_even_if_worker_changes_ticket_immediately_after_commit(self):
        insert_job = PaymentJob.objects.create

        def create_and_schedule(**values):
            job = insert_job(**values)
            transaction.on_commit(
                lambda: Ticket.objects.filter(pk=job.ticket_id).update(status='confirmed')
            )
            return job

        with patch.object(PaymentJob.objects, 'create', side_effect=create_and_schedule):
            view = self.reserve()
        self.assertEqual(view.status, 'pending')
        self.assertEqual(services.read_ticket(view.id).status, 'confirmed')

    def test_a17_rejects_before_sql_even_when_event_missing(self):
        invalid_cards = (
            CARD[:-1],
            CARD + '0',
            CARD[:-1] + 'x',
            CARD[:-1] + '１',
            CARD + ' ',
            int(CARD),
        )
        invalid_emails = ('synthetic-invalid.example', 'ß' * 125 + '@x.test', None)
        cases = [(PARTNER, value) for value in invalid_cards]
        cases.extend((services.PartnerBuyer(value), CARD) for value in invalid_emails)
        for buyer, card in cases:
            for event_id in (self.event.pk, uuid4()):
                with self.assertNoLogs(level='DEBUG'), self.assertNumQueries(0):
                    with self.assertRaises(services.LedgerError) as caught:
                        services.reserve(event_id, buyer, card)
                    self.assertEqual(str(caught.exception), 'invalid_request')
        self.assert_totals(0)

    def test_closed_or_missing_events_have_one_error(self):
        for status in (Event.Status.DRAFT, Event.Status.CANCELLED):
            Event.objects.filter(pk=self.event.pk).update(status=status)
            for event_id in (self.event.pk, uuid4()):
                with self.assertRaises(services.LedgerError) as caught:
                    services.reserve(event_id, PARTNER, CARD)
                self.assertEqual(caught.exception.code, 'event_not_available')
        self.assert_totals(0)

    def test_a32_code_collision_recovers_within_original_transaction(self):
        existing = self.reserve()
        txids = []
        codes = iter([existing.code, existing.code, 'CATRACA34980'])

        def next_code():
            with connection.cursor() as cursor:
                cursor.execute('SELECT txid_current()')
                txids.append(cursor.fetchone()[0])
            return next(codes)

        with patch.object(services, 'generate_code', side_effect=next_code):
            view = self.reserve()
        self.assertEqual(view.code, 'CATRACA34980')
        self.assertEqual(len(set(txids)), 1)
        self.assert_totals(2)

    def test_a32_exhausted_collisions_and_unrelated_constraint_have_distinct_retry_counts(self):
        existing = self.reserve()
        for code, expected_attempts in ((existing.code, 5), ('bad', 1)):
            with (
                patch.object(services, 'generate_code', return_value=code) as generator,
                self.assertRaises(services.LedgerStorageError),
            ):
                self.reserve()
            self.assertEqual(generator.call_count, expected_attempts)
            self.assert_totals(1)

    def test_a32_duplicate_ticket_id_does_not_retry_as_code_collision(self):
        existing = self.reserve()
        field = Ticket._meta.pk
        with (
            patch.object(field, 'get_default', return_value=existing.id),
            patch.object(services, 'generate_code', wraps=services.generate_code) as generator,
            self.assertRaises(services.LedgerStorageError),
        ):
            self.reserve()
        self.assertEqual(generator.call_count, 1)
        self.assert_totals(1)

    @override_settings(CAT_GATEWAY_SCALE='0.1')
    def test_explicit_test_scale_changes_persisted_delay(self):
        view = self.reserve()
        job = PaymentJob.objects.get(ticket_id=view.id)
        self.assertAlmostEqual((job.due_at - job.created_at).total_seconds(), 0.3, delta=0.1)

    def test_a32_job_failure_and_deferred_commit_failure_roll_back_both(self):
        with (
            patch.object(PaymentJob.objects, 'create', side_effect=OperationalError('synthetic')),
            self.assertRaises(services.LedgerStorageError),
        ):
            self.reserve()
        self.assert_totals(0)
        # The participant FK is deferred. This error occurs at the actual COMMIT.
        with self.assertRaises(services.LedgerStorageError):
            self.reserve(services.WebBuyer(uuid4(), 'missing@example.test'))
        self.assert_totals(0)

    def test_rejects_enclosing_transaction_instead_of_returning_uncommitted_ticket(self):
        with transaction.atomic(), self.assertRaises(RuntimeError):
            self.reserve()
        self.assert_totals(0)

    def test_retries_only_fully_aborted_transactions_with_bounded_attempts(self):
        for state, fail_count in (('40001', 1), ('40P01', 1), ('40001', 3)):
            with self.subTest(state=state, failures=fail_count):
                self.check_aborted_attempts(state, fail_count)

    def check_aborted_attempts(self, state, fail_count):
        insert_job = PaymentJob.objects.create
        txids = []

        def fail_in_database(**values):
            with connection.cursor() as cursor:
                cursor.execute('SELECT txid_current()')
                txids.append(cursor.fetchone()[0])
                if len(txids) <= fail_count:
                    if state == '40P01':
                        cursor.execute('DO $$ BEGIN RAISE deadlock_detected; END $$')
                    else:
                        cursor.execute('DO $$ BEGIN RAISE serialization_failure; END $$')
            return insert_job(**values)

        before = Ticket.objects.count()
        with patch.object(PaymentJob.objects, 'create', side_effect=fail_in_database):
            if fail_count == 3:
                with self.assertRaises(services.LedgerStorageError):
                    self.reserve()
                self.assert_totals(before)
            else:
                self.reserve()
                self.assert_totals(before + 1)
        expected = min(fail_count + 1, 3)
        self.assertEqual(len(txids), expected)
        self.assertEqual(len(set(txids)), expected)

    def test_never_replays_unknown_commit_result(self):
        commit = connection._commit

        def commit_then_disconnect():
            commit()
            raise OperationalError('lost acknowledgment')

        with (
            patch.object(connection, '_commit', side_effect=commit_then_disconnect),
            self.assertRaises(services.LedgerStorageError),
        ):
            self.reserve()
        self.assert_totals(1)

    def test_never_replays_committed_reservation_if_callback_transaction_aborts(self):
        insert_job = PaymentJob.objects.create

        def abort_callback():
            with connection.cursor() as cursor:
                cursor.execute('DO $$ BEGIN RAISE serialization_failure; END $$')

        def insert_with_callback(**values):
            job = insert_job(**values)
            transaction.on_commit(abort_callback)
            return job

        with (
            patch.object(PaymentJob.objects, 'create', side_effect=insert_with_callback),
            self.assertRaises(services.LedgerStorageError),
        ):
            self.reserve()
        self.assert_totals(1)

    def test_due_at_uses_database_wall_clock_after_wait_for_event_lock(self):
        pids = Queue()

        def reserve_while_locked():
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    pids.put(cursor.fetchone()[0])
                return self.reserve()
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as executor:
            with catalog.event_guard(self.event.pk):
                future = executor.submit(reserve_while_locked)
                pid = pids.get(timeout=10)
                with connection.cursor() as cursor:
                    deadline = monotonic() + 10
                    while monotonic() < deadline:
                        cursor.execute('SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))', [pid])
                        if cursor.fetchone()[0]:
                            break
                    else:
                        self.fail('Reservation did not wait for the event lock')
                    cursor.execute('SELECT clock_timestamp()')
                    before_unlock = cursor.fetchone()[0]
            view = future.result(timeout=10)
        job = PaymentJob.objects.get(ticket_id=view.id)
        self.assertGreaterEqual(job.due_at, before_unlock + timedelta(seconds=3))
        self.assertLess(job.due_at, job.created_at + timedelta(seconds=3.1))


class ReservationCapacityTests(TransactionTestCase):
    def check_round(self, clients, capacity):
        event = fixture_factory('event', status=Event.Status.PUBLISHED, capacity=capacity)
        started = Barrier(clients, timeout=20)

        def reserve_one(_):
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    pid = cursor.fetchone()[0]
                started.wait()
                try:
                    view = services.reserve(event.pk, PARTNER, CARD)
                    return pid, view.status
                except services.LedgerError as exc:
                    return pid, exc.code
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=clients) as executor:
            results = list(executor.map(reserve_one, range(clients)))
        self.assertEqual(len({pid for pid, _ in results}), clients)
        self.assertCountEqual(
            [status for _, status in results],
            ['pending'] * capacity + ['sold_out'] * (clients - capacity),
        )
        self.assertEqual(catalog.occupied_count(event.pk), capacity)
        self.assertEqual(event.tickets.count(), capacity)
        self.assertEqual(PaymentJob.objects.filter(ticket__event=event).count(), capacity)

    def test_a14_ten_fresh_events_each_admit_five_of_thirty(self):
        for number in range(10):
            with self.subTest(round=number + 1):
                self.check_round(30, 5)

    def test_a14_two_buyers_one_seat(self):
        self.check_round(2, 1)
