from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from threading import Barrier
from time import monotonic, sleep
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from accounts.access import Unauthenticated, WrongRole, require_organizer, require_participant
from catalog.services import event_guard
from catraca_platform.clock import clock_now
from coredata.models import Event, Ticket
from django.db import connection
from django.test import Client, LiveServerTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from operations.services import admit

from tests.fixtures import fixture_factory
from tests.test_operations_support import make_ticket, operation_hooks

INVALID = 'Ingresso inválido para este evento'
CANCELLED = 'Evento cancelado'
UNCONFIRMED = 'Ingresso não confirmado'
USED = 'Ingresso já utilizado'
ALLOWED = 'Entrada liberada'


class AdmissionWebTests(TestCase):
    def setUp(self):
        self.enterContext(operation_hooks())
        self.event = fixture_factory('event', status=Event.Status.PUBLISHED)
        self.client.force_login(self.event.owner)
        self.url = f'/gestao/eventos/{self.event.pk}/'
        self.endpoint = self.url + 'entrada/'

    def post_code(self, code, expected):
        response = self.client.post(self.endpoint, {'code': code}, follow=True)
        self.assertEqual(response.redirect_chain, [(self.url, 302)])
        self.assertContains(response, f'<span data-testid="admission-result">{expected}</span>')
        return response

    def test_a25_published_owner_can_find_admission_form(self):
        response = self.client.get(self.url)
        self.assertContains(response, f'action="{self.endpoint}"')
        self.assertContains(response, 'Código do ingresso')
        self.assertContains(response, 'Validar entrada')

    def test_a25_decision_order_and_single_timestamp(self):
        other = make_ticket(fixture_factory('event'), Ticket.Status.CONFIRMED)
        for code in ('', 'A' * 12, other.code, 'a\x00b', 'AAßAAAAAAAAB'):
            with self.subTest(code=code):
                self.post_code(code, INVALID)
        for status in ('pending', 'declined', 'cancelled', 'refunded'):
            stamp = clock_now() if status == 'refunded' else None
            ticket = make_ticket(self.event, status, checked_in_at=stamp)
            self.post_code(ticket.code, UNCONFIRMED)
            ticket.refresh_from_db()
            self.assertEqual((ticket.status, ticket.checked_in_at), (status, stamp))

        ticket = make_ticket(self.event, Ticket.Status.CONFIRMED)
        self.post_code(f' {ticket.code.lower()} ', ALLOWED)
        ticket.refresh_from_db()
        original = ticket.checked_in_at
        self.assertIsNotNone(original)
        self.post_code(ticket.code, USED)
        ticket.refresh_from_db()
        self.assertEqual((ticket.status, ticket.checked_in_at), ('confirmed', original))
        other.refresh_from_db()
        self.assertIsNone(other.checked_in_at)

    def test_a25_lock_order_and_ticket_scope(self):
        other = make_ticket(fixture_factory('event'), Ticket.Status.CONFIRMED)
        with CaptureQueriesContext(connection) as captured:
            outcome = admit(require_organizer(self.event.owner), self.event.pk, other.code)
        self.assertEqual(outcome, INVALID)
        locks = [entry['sql'] for entry in captured if 'FOR UPDATE' in entry['sql']]
        self.assertEqual(len(locks), 2)
        self.assertIn('FROM "coredata_event"', locks[0])
        self.assertIn('"coredata_event"."owner_id" =', locks[0])
        self.assertIn('FROM "coredata_ticket"', locks[1])
        self.assertIn('"coredata_ticket"."event_id" =', locks[1])
        self.assertIn(self.event.pk.hex, locks[1].replace('-', ''))
        self.assertIn(other.code, locks[1])

    def test_a25_cancelled_page_and_direct_post_precedence(self):
        self.event.status = Event.Status.CANCELLED
        self.event.save(update_fields=['status'])
        own = make_ticket(self.event, Ticket.Status.REFUNDED, checked_in_at=clock_now())
        original = own.checked_in_at
        other = make_ticket(fixture_factory('event'), Ticket.Status.CONFIRMED)
        page = self.client.get(self.url)
        self.assertContains(page, 'Evento cancelado')
        self.assertNotContains(page, 'Código do ingresso')
        self.post_code(other.code, INVALID)
        self.post_code('X' * 12, INVALID)
        self.post_code(own.code, CANCELLED)
        own.refresh_from_db()
        self.assertEqual(own.checked_in_at, original)

    def test_a25_role_owner_method_csrf_and_missing_actor(self):
        ticket = make_ticket(self.event, Ticket.Status.CONFIRMED)
        participant = fixture_factory('participant')
        with self.assertRaises(Unauthenticated):
            admit(None, self.event.pk, ticket.code)
        with self.assertRaises(WrongRole):
            admit(require_participant(participant), self.event.pk, ticket.code)
        self.assertEqual(self.client.get(self.endpoint).status_code, 405)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.event.owner)
        self.assertEqual(csrf.post(self.endpoint, {'code': ticket.code}).status_code, 403)
        for user, expected in (
            (None, 403),
            (participant, 403),
            (fixture_factory('organizer'), 404),
        ):
            with self.subTest(user=user and user.role):
                client = Client()
                if user:
                    client.force_login(user)
                data = {'code': ticket.code, 'owner_id': self.event.owner_id, 'role': 'organizer'}
                denied = client.post(self.endpoint, data)
                self.assertEqual(denied.status_code, expected)
                missing = client.post(f'/gestao/eventos/{uuid4()}/entrada/', data)
                self.assertEqual(denied.content, missing.content)
                self.assertNotIn(ticket.code.encode(), denied.content)
        ticket.refresh_from_db()
        self.assertIsNone(ticket.checked_in_at)


@override_settings(STATIC_URL='/static/')
class AdmissionRaceTests(LiveServerTestCase):
    def post_operation(self, session, *, url, action, fields, start=None):
        cookies = SimpleCookie()
        for key, morsel in session.cookies.items():
            cookies[key] = morsel.value
        body = urlencode(fields | {'csrfmiddlewaretoken': cookies['csrftoken'].value})
        host = urlsplit(self.live_server_url)
        http = HTTPConnection(host.hostname, host.port, timeout=15)
        try:
            if start is not None:
                start.wait(10)
            http.request(
                'POST',
                url + action,
                body,
                {
                    'Cookie': '; '.join(c.OutputString(attrs=[]) for c in cookies.values()),
                    'Content-Type': 'application/x-www-form-urlencoded',
                },
            )
            response = http.getresponse()
            response.read()
            self.assertEqual((response.status, response.getheader('Location')), (302, url))
            for key, value in response.getheaders():
                if key.lower() == 'set-cookie':
                    cookies.load(value)
            http.request(
                'GET',
                url,
                headers={'Cookie': '; '.join(c.OutputString(attrs=[]) for c in cookies.values())},
            )
            page = http.getresponse()
            self.assertEqual(page.status, 200)
            return page.read().decode()
        finally:
            http.close()

    def admission_result(self, html):
        for result in (ALLOWED, USED, CANCELLED):
            if f'<span data-testid="admission-result">{result}</span>' in html:
                return result
        self.fail('Missing admission result')

    def test_a25_ten_simultaneous_http_posts_two_owner_sessions(self):
        self.enterContext(operation_hooks())
        owner = fixture_factory('organizer')
        sessions = []
        for _ in range(2):
            client = Client(enforce_csrf_checks=True)
            client.force_login(owner)
            client.get('/conta/entrar/')
            sessions.append(client)
        for round_number in range(2):
            event = fixture_factory('event', owner=owner, status=Event.Status.PUBLISHED)
            ticket = make_ticket(event, Ticket.Status.CONFIRMED)
            url = f'/gestao/eventos/{event.pk}/'
            for client in sessions:
                client.get(url)
            start = Barrier(10)

            with ThreadPoolExecutor(max_workers=10) as pool:
                post = partial(
                    self.post_operation,
                    start=start,
                    url=url,
                    action='entrada/',
                    fields={'code': ticket.code},
                )
                results = Counter(
                    self.admission_result(html) for html in pool.map(post, sessions * 5)
                )
            self.assertEqual(results, {ALLOWED: 1, USED: 9})
            ticket.refresh_from_db()
            self.assertIsNotNone(ticket.checked_in_at)
            original = ticket.checked_in_at
            sessions[0].post(
                url + 'entrada/',
                {
                    'code': ticket.code,
                    'csrfmiddlewaretoken': sessions[0].cookies['csrftoken'].value,
                },
            )
            ticket.refresh_from_db()
            self.assertEqual((ticket.status, ticket.checked_in_at), ('confirmed', original))
            print(
                f'A25 round={round_number + 1} event={event.pk} allowed=1 used=9 checked_in_at={original.isoformat()}'
            )

    def waiting_backend(self, blocker, request):
        deadline = monotonic() + 5
        with connection.cursor() as cursor:
            while monotonic() < deadline:
                self.assertFalse(request.done(), 'Request returned before obtaining its event lock')
                cursor.execute('SELECT pg_stat_clear_snapshot()')
                cursor.execute(
                    'SELECT pid, query FROM pg_stat_activity WHERE %s = ANY(pg_blocking_pids(pid))',
                    [blocker],
                )
                for pid, query in cursor.fetchall():
                    if 'FROM "coredata_event"' in query and 'FOR UPDATE' in query:
                        return pid
                sleep(0.01)
        self.fail('PostgreSQL did not observe the expected event lock wait')

    def test_a36_admit_cancel_http_in_both_observed_lock_orders(self):
        self.enterContext(operation_hooks())
        owner = fixture_factory('organizer')
        actor = require_organizer(owner)
        sessions = [Client(enforce_csrf_checks=True) for _ in range(2)]
        for client in sessions:
            client.force_login(owner)
        for round_number in range(10):
            cancel_first = round_number % 2 == 0
            event = fixture_factory('event', owner=owner, status=Event.Status.PUBLISHED)
            ticket = make_ticket(event, Ticket.Status.CONFIRMED)
            url = f'/gestao/eventos/{event.pk}/'
            for client in sessions:
                client.get(url)
            cancel = partial(
                self.post_operation, sessions[0], url=url, action='cancelar/', fields={}
            )
            admit = partial(
                self.post_operation,
                sessions[1],
                url=url,
                action='entrada/',
                fields={'code': ticket.code},
            )
            first, second = (cancel, admit) if cancel_first else (admit, cancel)
            with ThreadPoolExecutor(max_workers=2) as pool:
                with event_guard(event.pk, actor):
                    first_response = pool.submit(first)
                    first_pid = self.waiting_backend(
                        connection.connection.info.backend_pid, first_response
                    )
                    second_response = pool.submit(second)
                    second_pid = self.waiting_backend(first_pid, second_response)
                first_page, second_page = first_response.result(), second_response.result()
            admission_page = second_page if cancel_first else first_page
            outcome = self.admission_result(admission_page)
            self.assertEqual(outcome, CANCELLED if cancel_first else ALLOWED)
            ticket.refresh_from_db()
            event.refresh_from_db()
            self.assertEqual((event.status, ticket.status), ('cancelled', 'refunded'))
            self.assertEqual(ticket.checked_in_at is None, cancel_first)
            if not cancel_first:
                self.assertLessEqual(ticket.checked_in_at, event.cancelled_at)
            self.assertFalse(event.tickets.filter(status__in=['pending', 'confirmed']).exists())
            print(
                f'A36 event={event.pk} cancel_first={cancel_first} wait_chain={first_pid}->{second_pid} POST=302/302 GET=200/200 outcome={outcome} refunded=1 checked_in={not cancel_first}'
            )
