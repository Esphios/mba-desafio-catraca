from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from catraca_platform.clock import clock_now
from coredata.models import Event
from django.test import Client, TestCase

from tests.fixtures import fixture_factory

CREATE_URL = '/gestao/eventos/novo/'
NOW = datetime(2030, 5, 15, 18, 30, tzinfo=UTC)


class CreateEventTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organizer = fixture_factory('organizer')
        cls.other_organizer = fixture_factory('organizer')
        cls.participant = fixture_factory('participant')

    def setUp(self):
        self.client.force_login(self.organizer)
        self.payload = {
            'name': '  Feira de maio  ',
            'venue': '  Galpão  ',
            'starts_at': '2030-05-16T15:30:00-03:00',
            'capacity': '3',
            'price': '100,15',
        }

    def test_a09_rejects_invalid_creation_without_persisting(self):
        cases = (
            ('name', ' '),
            ('venue', ''),
            ('capacity', '0'),
            ('capacity', '-1'),
            ('capacity', '1.5'),
            ('capacity', '1.0'),
            ('capacity', '2147483648'),
            ('price', '0'),
            ('price', '0.001'),
            ('price', '1.000'),
            ('price', '1.000,00'),
            ('price', '1e2'),
            ('price', '90071992547409.92'),
            ('starts_at', 'ontem'),
            ('starts_at', '2030-05-14T18:30:00Z'),
            ('starts_at', '2030-05-15T15:30:00-03:00'),
        )
        with patch('catraca_platform.clock.clock_now', return_value=NOW):
            for field, value in cases:
                with self.subTest(field=field, value=value):
                    response = self.client.post(CREATE_URL, self.payload | {field: value})
                    self.assertIn(response.status_code, (200, 422))
                    self.assertIn(field, response.context['form'].errors)
                    self.assertEqual(Event.objects.count(), 0)

    def test_a09_creates_normalized_draft_for_session_actor(self):
        with patch('catraca_platform.clock.clock_now', return_value=NOW):
            response = self.client.post(
                CREATE_URL,
                self.payload
                | {'owner_id': self.other_organizer.pk, 'status': Event.Status.PUBLISHED},
            )

        self.assertEqual(response.status_code, 302)
        event = Event.objects.get()
        self.assertEqual(event.owner_id, self.organizer.pk)
        self.assertEqual(event.name, 'Feira de maio')
        self.assertEqual(event.venue, 'Galpão')
        self.assertEqual(event.starts_at, NOW + timedelta(days=1))
        self.assertEqual(event.capacity, 3)
        self.assertEqual(event.price_cents, 10015)
        self.assertEqual(event.status, Event.Status.DRAFT)
        self.assertIsNone(event.published_at)
        self.assertIsNone(event.cancelled_at)

    def test_a09_accepts_both_decimal_separators_and_numeric_limits(self):
        cases = (
            ('1', '0.01', 1, 1),
            ('2147483647', '90071992547409,91', 2147483647, 9007199254740991),
        )
        with patch('catraca_platform.clock.clock_now', return_value=NOW):
            for capacity, price, expected_capacity, expected_cents in cases:
                with self.subTest(capacity=capacity, price=price):
                    response = self.client.post(
                        CREATE_URL, self.payload | {'capacity': capacity, 'price': price}
                    )
                    self.assertEqual(response.status_code, 302)
                    self.assertTrue(
                        Event.objects.filter(
                            capacity=expected_capacity, price_cents=expected_cents
                        ).exists()
                    )

    def test_draft_form_has_accessible_fields_and_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.organizer)
        response = client.get(CREATE_URL)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        for label in ('Nome', 'Início', 'Local', 'Lotação', 'Preço'):
            self.assertContains(response, f'>{label}</label>')
        self.assertContains(response, 'Criar evento')
        self.assertEqual(client.post(CREATE_URL, self.payload).status_code, 403)
        self.assertEqual(Event.objects.count(), 0)

    def test_creation_requires_authenticated_organizer(self):
        self.client.logout()
        self.assertRedirects(
            self.client.get(CREATE_URL),
            f'/conta/entrar/?next={CREATE_URL}',
            fetch_redirect_response=False,
        )
        self.assertEqual(self.client.post(CREATE_URL, self.payload).status_code, 403)
        self.client.force_login(self.participant)
        self.assertEqual(self.client.get(CREATE_URL).status_code, 403)
        self.assertEqual(self.client.post(CREATE_URL, self.payload).status_code, 403)
        self.assertEqual(Event.objects.count(), 0)


class CatalogFoundationTests(TestCase):
    def test_x02_migrated_postgres_uses_foundation_clock_for_drafts(self):
        organizer = fixture_factory('organizer')
        self.client.force_login(organizer)
        start = clock_now().replace(microsecond=0)
        local = start.astimezone(ZoneInfo('America/Sao_Paulo'))
        self.assertFalse(Event.objects.exists())
        data = {'name': 'Evento X02', 'venue': 'Galpão', 'capacity': '5', 'price': '123,45'}

        past = (local - timedelta(days=1)).strftime('%Y-%m-%dT%H:%M:%S')
        response = self.client.post(CREATE_URL, data | {'starts_at': past})
        self.assertEqual(response.status_code, 422)
        self.assertIn('starts_at', response.context['form'].errors)
        self.assertFalse(Event.objects.exists())

        future = (local + timedelta(days=1)).strftime('%Y-%m-%dT%H:%M:%S')
        response = self.client.post(CREATE_URL, data | {'starts_at': future})
        self.assertEqual(response.status_code, 302)
        event = Event.objects.get()
        self.assertEqual(event.owner_id, organizer.pk)
        self.assertEqual(event.status, Event.Status.DRAFT)
        self.assertEqual(event.starts_at, start + timedelta(days=1))
        self.assertEqual(event.price_cents, 12_345)
