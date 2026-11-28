from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from threading import Event as ThreadEvent
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

from catalog import services as catalog
from coredata.models import Event, PaymentJob, Ticket
from django.db import OperationalError, connection
from django.db.models.functions import Now
from django.test import TransactionTestCase
from ledger import services
from worker.main import worker_command

from tests.fixtures import fixture_factory


class SettlementTests(TransactionTestCase):
    def setUp(self):
        self.event = fixture_factory('event', status=Event.Status.PUBLISHED, capacity=50)

    def purchase(self, event=None):
        return services.reserve(
            (event or self.event).pk,
            services.PartnerBuyer('buyer@example.test'),
            '0123456789010001',
        )

    def make_due(self, event=None):
        ticket = self.purchase(event)
        job = PaymentJob.objects.get(ticket_id=ticket.id)
        PaymentJob.objects.filter(pk=job.pk).update(due_at=Now() - timedelta(seconds=1))
        return job

    def test_a33_discovery_is_bounded_ordered_and_does_not_lock_rows(self):
        jobs = [self.make_due() for _ in range(33)]
        self.purchase()
        expected = list(
            PaymentJob.objects.order_by('due_at', 'id').values_list('id', flat=True)[:32]
        )
        with self.assertNumQueries(1) as queries:
            self.assertEqual(services.due_job_ids(), expected)
        self.assertNotIn('FOR UPDATE', queries.captured_queries[0]['sql'].upper())
        self.assertNotIn(jobs[-1].pk, expected)

    def test_a33_rechecks_deadline_under_ordered_row_locks_and_applies_only_once(self):
        job = self.make_due()
        self.assertEqual(services.due_job_ids(), [job.pk])
        PaymentJob.objects.filter(pk=job.pk).update(due_at=Now() + timedelta(days=1))
        locked_tables = []

        def record(execute, sql, params, many, context):
            if 'FOR UPDATE' in sql:
                locked_tables.append(sql.split(' FROM "')[1].split('"')[0])
            return execute(sql, params, many, context)

        with connection.execute_wrapper(record):
            self.assertEqual(services.resolve_due(job.pk), 'not_due')
        self.assertEqual(
            locked_tables, ['coredata_event', 'coredata_ticket', 'coredata_paymentjob']
        )
        job.refresh_from_db()
        self.assertEqual(
            (job.state, job.processed_at, job.ticket.status), ('queued', None, 'pending')
        )
        PaymentJob.objects.filter(pk=job.pk).update(due_at=Now())
        self.assertEqual(services.resolve_due(job.pk), 'applied')
        job.refresh_from_db()
        processed = job.processed_at
        self.assertEqual((job.state, job.ticket.status), ('done', 'confirmed'))
        self.assertEqual(services.resolve_due(job.pk), 'ignored')
        self.assertEqual(services.resolve_due(uuid4()), 'ignored')
        job.refresh_from_db()
        self.assertEqual(job.processed_at, processed)

    def test_a16_ignores_non_pending_tickets_and_unpublished_events(self):
        for state in ('confirmed', 'declined', 'cancelled', 'refunded'):
            job = self.make_due()
            Ticket.objects.filter(pk=job.ticket_id).update(status=state)
            self.assertEqual(services.resolve_due(job.pk), 'ignored')
            job.refresh_from_db()
            self.assertEqual(job.ticket.status, state)
            self.assertEqual(job.state, 'ignored')
            self.assertIsNotNone(job.processed_at)
        for status in ('draft', 'cancelled'):
            event = fixture_factory('event', status=Event.Status.PUBLISHED)
            job = self.make_due(event)
            Event.objects.filter(pk=event.pk).update(status=status)
            self.assertEqual(services.resolve_due(job.pk), 'ignored')
            job.refresh_from_db()
            self.assertEqual((job.state, job.ticket.status), ('ignored', 'pending'))

    def test_a16_transition_table_preserves_terminals_price_and_admission(self):
        allowed = {
            ('pending', 'confirmed'),
            ('pending', 'declined'),
            ('pending', 'cancelled'),
            ('confirmed', 'refunded'),
        }
        view = self.purchase()
        Ticket.objects.filter(pk=view.id).update(checked_in_at=Now())
        checked_in = Ticket.objects.get(pk=view.id).checked_in_at
        for first in Ticket.Status.values:
            for target in Ticket.Status.values:
                with self.subTest(first=first, target=target), catalog.event_guard(self.event.pk):
                    Ticket.objects.filter(pk=view.id).update(status=first)
                    ticket = Ticket.objects.select_for_update().get(pk=view.id)
                    changed = services.transition_ticket(ticket, target)
                    self.assertEqual(changed, (first, target) in allowed)
                    ticket.refresh_from_db()
                    self.assertEqual(ticket.status, target if changed else first)
                    self.assertEqual(
                        (ticket.price_cents, ticket.checked_in_at), (view.price_cents, checked_in)
                    )

    def test_a16_worker_preserves_prices_across_catalog_edit(self):
        from accounts.access import require_organizer

        first = self.make_due()
        event = self.event
        catalog.edit_event(
            require_organizer(event.owner),
            event.pk,
            catalog.EventEdit(event.name, event.venue, event.starts_at, event.capacity, 2500),
        )
        second = self.make_due()
        for job, expected in ((first, 1000), (second, 2500)):
            self.assertEqual(services.resolve_due(job.pk), 'applied')
            self.assertEqual(services.read_ticket(job.ticket_id).price_cents, expected)

    def test_a33_rollback_releases_event_to_other_worker_and_different_event_can_progress(self):
        job = self.make_due()
        independent = self.make_due(fixture_factory('event', status=Event.Status.PUBLISHED))
        after_ticket_write = ThreadEvent()
        allow_rollback = ThreadEvent()
        second_pid = Queue()

        def injected_failure(execute, sql, params, many, context):
            if sql.startswith('UPDATE "coredata_paymentjob"'):
                after_ticket_write.set()
                if not allow_rollback.wait(10):
                    raise AssertionError('test did not release failed transaction')
                raise OperationalError('injected before job completion')
            return execute(sql, params, many, context)

        def failed_worker():
            try:
                with connection.execute_wrapper(injected_failure):
                    return services.resolve_due(job.pk)
            finally:
                connection.close()

        def queued_worker():
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    second_pid.put(cursor.fetchone()[0])
                return services.resolve_due(job.pk)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(failed_worker)
            try:
                self.assertTrue(after_ticket_write.wait(10))
                second = executor.submit(queued_worker)
                pid = second_pid.get(timeout=10)
                deadline = monotonic() + 10
                with connection.cursor() as cursor:
                    while monotonic() < deadline:
                        cursor.execute('SELECT cardinality(pg_blocking_pids(%s))', [pid])
                        if cursor.fetchone()[0]:
                            break
                    else:
                        self.fail('Second worker was not waiting for the first')
                self.assertEqual(services.resolve_due(independent.pk), 'applied')
                self.assertEqual(services.read_ticket(job.ticket_id).status, 'pending')
            finally:
                allow_rollback.set()
            with self.assertRaises(services.LedgerStorageError):
                first.result(timeout=10)
            self.assertEqual(second.result(timeout=10), 'applied')
        self.assertEqual(services.resolve_due(job.pk), 'ignored')
        job.refresh_from_db()
        self.assertEqual((job.state, job.ticket.status), ('done', 'confirmed'))

    def test_a33_retries_whole_settlement_after_postgres_abort(self):
        job = self.make_due()
        calls = 0
        save = PaymentJob.save

        def abort_first(instance, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                with connection.cursor() as cursor:
                    cursor.execute('DO $$ BEGIN RAISE serialization_failure; END $$')
            return save(instance, **kwargs)

        with patch.object(PaymentJob, 'save', abort_first):
            self.assertEqual(services.resolve_due(job.pk), 'applied')
        self.assertEqual(calls, 2)
        job.refresh_from_db()
        self.assertEqual((job.state, job.ticket.status), ('done', 'confirmed'))

    def test_worker_database_failure_backs_off_and_recovers_without_logging_exception_data(self):
        stop = ThreadEvent()
        waits = []
        job = self.make_due()
        discover = services.due_job_routes

        def recover(deferred_events):
            if len(waits) < 6:
                raise OperationalError('synthetic-private-marker')
            return discover(deferred_events)

        def observe_wait(delay):
            waits.append(delay)
            if len(waits) > 6:
                stop.set()

        with (
            patch.object(services, 'due_job_routes', side_effect=recover),
            patch.object(stop, 'wait', side_effect=observe_wait),
            self.assertLogs('worker.main', level='WARNING') as captured,
        ):
            self.assertEqual(worker_command('test-worker-backoff', stop), 0)
        self.assertEqual(waits, [0.1, 0.2, 0.4, 0.8, 1.0, 1.0, 0.1])
        self.assertNotIn('synthetic-private-marker', ' '.join(captured.output))
        job.refresh_from_db()
        self.assertEqual((job.state, job.ticket.status), ('done', 'confirmed'))
