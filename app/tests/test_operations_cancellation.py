import multiprocessing
from functools import partial
from time import monotonic, sleep
from uuid import uuid4

from accounts.access import Unauthenticated, WrongRole, require_organizer, require_participant
from catalog.services import EventEdit, edit_event, public_detail
from coredata.models import Event, PaymentJob, Ticket
from django.db import IntegrityError, connection, connections, transaction
from django.db.models.functions import Now
from django.test import Client, TestCase, TransactionTestCase, override_settings
from ledger.services import LedgerError, PartnerBuyer, read_ticket, reserve, resolve_due
from operations.services import cancel_event
from worker.main import main as worker_main

from tests.fixtures import fixture_factory
from tests.test_operations_support import make_ticket, observed_event_race, operation_hooks


class CancellationWebTests(TestCase):
    def setUp(self):
        self.enterContext(operation_hooks())
        self.event = fixture_factory('event', status=Event.Status.PUBLISHED)
        self.client.force_login(self.event.owner)
        self.url = f'/gestao/eventos/{self.event.pk}/'
        self.action = self.url + 'cancelar/'

    def test_a26_published_event_cancels_from_management(self):
        self.assertContains(self.client.get(self.url), f'action="{self.action}"')
        self.assertRedirects(self.client.post(self.action), self.url)
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, Event.Status.CANCELLED)
        self.assertIsNotNone(self.event.cancelled_at)
        original = Event.objects.values().get(pk=self.event.pk)
        page = self.client.get(self.url)
        self.assertContains(page, 'Evento cancelado')
        for label in ('Cancelar evento', 'Validar entrada', 'Salvar', 'Publicar'):
            self.assertNotContains(page, label)
        for action in ('cancelar/', 'editar/', 'publicar/'):
            with self.subTest(action=action):
                self.assertEqual(self.client.post(self.url + action).status_code, 409)
        self.assertEqual(Event.objects.values().get(pk=self.event.pk), original)
        self.assertIsNone(public_detail(self.event.pk))

    def test_a26_draft_refused_and_unauthorized_requests_have_no_effect(self):
        draft = fixture_factory('event', owner=self.event.owner)
        draft_url = f'/gestao/eventos/{draft.pk}/'
        self.assertNotContains(self.client.get(draft_url), 'Cancelar evento')
        self.assertEqual(self.client.post(draft_url + 'cancelar/').status_code, 409)
        draft.refresh_from_db()
        self.assertEqual((draft.status, draft.cancelled_at), ('draft', None))
        self.assertEqual(self.client.get(self.action).status_code, 405)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.event.owner)
        self.assertEqual(csrf.post(self.action).status_code, 403)
        participant = fixture_factory('participant')
        with self.assertRaises(Unauthenticated):
            cancel_event(None, self.event.pk)
        with self.assertRaises(WrongRole):
            cancel_event(require_participant(participant), self.event.pk)
        for user, expected in (
            (None, 403),
            (participant, 403),
            (fixture_factory('organizer'), 404),
        ):
            client = Client()
            if user:
                client.force_login(user)
            forged = {'owner_id': self.event.owner_id, 'role': 'organizer'}
            denied = client.post(self.action, forged)
            missing = client.post(f'/gestao/eventos/{uuid4()}/cancelar/', forged)
            self.assertEqual((denied.status_code, denied.content), (expected, missing.content))
        self.event.refresh_from_db()
        self.assertEqual((self.event.status, self.event.cancelled_at), ('published', None))


class CancellationTransactionTests(TransactionTestCase):
    def test_a26_constraint_failure_rolls_back_event_and_preceding_ticket(self):
        event = fixture_factory('event', status=Event.Status.PUBLISHED)
        tickets = sorted(
            [make_ticket(event, 'confirmed'), make_ticket(event, 'confirmed')], key=lambda t: t.pk
        )
        # A real constraint fails at the second ticket in lock order.
        with connection.cursor() as cursor:
            cursor.execute(
                'ALTER TABLE coredata_ticket ADD CONSTRAINT a26_reject_refund '
                "CHECK (id <> %s OR status <> 'refunded')",
                [tickets[1].pk],
            )
        try:
            with self.assertRaises(IntegrityError):
                cancel_event(require_organizer(event.owner), event.pk)
            event.refresh_from_db()
            self.assertEqual((event.status, event.cancelled_at), ('published', None))
            self.assertEqual(
                list(event.tickets.values_list('status', flat=True)), ['confirmed'] * 2
            )
        finally:
            with connection.cursor() as cursor:
                cursor.execute('ALTER TABLE coredata_ticket DROP CONSTRAINT a26_reject_refund')

    def test_a26_service_cannot_report_success_from_uncommitted_outer_transaction(self):
        event = fixture_factory('event', status=Event.Status.PUBLISHED)
        with transaction.atomic(), self.assertRaises(RuntimeError):
            cancel_event(require_organizer(event.owner), event.pk)
        event.refresh_from_db()
        self.assertEqual((event.status, event.cancelled_at), ('published', None))

    @override_settings(CAT_PROFILE='demo', CAT_GATEWAY_SCALE='1', CAT_WORKER_ID='a26-worker')
    def test_a26_x13_worker_at_default_deadline_cannot_revive_cancelled_ticket(self):
        self.enterContext(operation_hooks())
        owner = fixture_factory('organizer')
        event = fixture_factory('event', owner=owner, status=Event.Status.PUBLISHED)
        self.client.force_login(owner)
        url = f'/gestao/eventos/{event.pk}/'
        buyer = PartnerBuyer('a26@example.test')
        approved = reserve(event.pk, buyer, '0123456789010001')
        declined = reserve(event.pk, buyer, '0123456789010002')
        untouched = make_ticket(
            fixture_factory('event', status=Event.Status.PUBLISHED), 'confirmed'
        )

        connections.close_all()
        process = multiprocessing.get_context('fork').Process(target=worker_main)
        process.start()
        try:
            deadline = monotonic() + 5
            while event.tickets.filter(status='pending').exists():
                self.assertLess(monotonic(), deadline)
                sleep(0.05)
            self.assertEqual(Ticket.objects.get(pk=declined.id).status, 'declined')
            self.assertRedirects(self.client.post(url + 'entrada/', {'code': approved.code}), url)
            original = Ticket.objects.get(pk=approved.id)
            self.assertIsNotNone(original.checked_in_at)

            edit_event(
                require_organizer(owner),
                event.pk,
                EventEdit(event.name, event.venue, event.starts_at, event.capacity, 2500),
            )
            slow_start = monotonic()
            slow = reserve(event.pk, buyer, '0123456789010003')
            self.assertEqual(PaymentJob.objects.get(ticket_id=slow.id).state, 'queued')
            before = self.client.get(url)
            for metric, value in (
                ('confirmed', 1),
                ('checkins', 1),
                ('pending', 1),
                ('revenue', 'R$ 10,00'),
            ):
                self.assertContains(
                    before, f'<dd data-testid="metric-{metric}">{value}</dd>', html=True
                )
            self.assertEqual((approved.price_cents, slow.price_cents), (1000, 2500))
            start = monotonic()
            self.assertRedirects(self.client.post(url + 'cancelar/'), url)

            def states():
                return dict(event.tickets.values_list('id', 'status'))

            self.assertEqual(
                states(), {approved.id: 'refunded', declined.id: 'declined', slow.id: 'cancelled'}
            )
            elapsed = monotonic() - start
            self.assertLessEqual(elapsed, 10)
            self.assertLess(monotonic() - slow_start, 30)
            self.assertEqual(PaymentJob.objects.get(ticket_id=slow.id).state, 'queued')
            snapshot = list(event.tickets.order_by('id').values())
            refunded = Ticket.objects.get(pk=approved.id)
            self.assertEqual(
                (refunded.price_cents, refunded.checked_in_at),
                (original.price_cents, original.checked_in_at),
            )
            sleep(max(0, 45 - (monotonic() - start)))
            self.assertTrue(process.is_alive())
            self.assertEqual(list(event.tickets.order_by('id').values()), snapshot)
            terminal_job = PaymentJob.objects.get(ticket_id=slow.id)
            self.assertEqual(terminal_job.state, 'ignored')
            self.assertGreaterEqual(terminal_job.processed_at, terminal_job.due_at)
            after = self.client.get(url)
            for metric, value in (
                ('confirmed', 0),
                ('checkins', 0),
                ('pending', 0),
                ('available', 0),
                ('revenue', 'R$ 0,00'),
                ('refunded', 1),
            ):
                self.assertContains(
                    after, f'<dd data-testid="metric-{metric}">{value}</dd>', html=True
                )
            history = read_ticket(approved.id)
            self.assertEqual(
                (history.status, history.checked_in, history.price_cents), ('refunded', True, 1000)
            )
            self.assertEqual(
                (read_ticket(slow.id).status, read_ticket(slow.id).price_cents), ('cancelled', 2500)
            )
            untouched.refresh_from_db()
            self.assertEqual(untouched.status, 'confirmed')
            print(
                f'A26 event={event.pk} cancel_visible={elapsed:.3f}s rechecked={monotonic() - start:.3f}s slow_job={terminal_job.state}'
            )
        finally:
            process.terminate()
            process.join(4)
            if process.is_alive():
                process.kill()
                process.join(4)

    def test_a26_reserve_and_cancel_in_both_observed_lock_orders(self):
        for cancel_first in (False, True):
            event = fixture_factory('event', status=Event.Status.PUBLISHED)
            cancel = partial(cancel_event, require_organizer(event.owner), event.pk)
            buy = partial(reserve, event.pk, PartnerBuyer('race@example.test'), '0123456789010001')
            if cancel_first:
                cancelled, purchase = observed_event_race(cancel, buy)
                with self.assertRaises(LedgerError) as caught:
                    purchase.result()
                self.assertEqual(caught.exception.code, 'event_not_available')
                self.assertFalse(event.tickets.exists())
            else:
                purchase, cancelled = observed_event_race(buy, cancel)
                self.assertEqual(Ticket.objects.get(pk=purchase.result().id).status, 'cancelled')
                self.assertEqual(PaymentJob.objects.get(ticket__event=event).state, 'queued')
            self.assertEqual(cancelled.result(), 'cancelled')
            event.refresh_from_db()
            self.assertEqual(event.status, 'cancelled')

    def test_a26_gateway_and_cancel_in_both_observed_lock_orders(self):
        for suffix, terminal in (('0001', 'refunded'), ('0002', 'declined')):
            for cancel_first in (False, True):
                event = fixture_factory('event', status=Event.Status.PUBLISHED)
                ticket = reserve(
                    event.pk, PartnerBuyer('race@example.test'), '012345678901' + suffix
                )
                job = PaymentJob.objects.get(ticket_id=ticket.id)
                PaymentJob.objects.filter(pk=job.pk).update(due_at=Now())
                settle = partial(resolve_due, job.pk)
                cancel = partial(cancel_event, require_organizer(event.owner), event.pk)
                if cancel_first:
                    cancelled, worker = observed_event_race(cancel, settle)
                else:
                    worker, cancelled = observed_event_race(settle, cancel)
                self.assertEqual(cancelled.result(), 'cancelled')
                self.assertEqual(worker.result(), 'ignored' if cancel_first else 'applied')
                job.refresh_from_db()
                self.assertEqual(job.state, 'ignored' if cancel_first else 'done')
                self.assertEqual(job.ticket.status, 'cancelled' if cancel_first else terminal)
                event.refresh_from_db()
                self.assertEqual(event.status, 'cancelled')
