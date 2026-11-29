from uuid import UUID, uuid4

from coredata.models import Event, PaymentJob, Ticket
from django.db import OperationalError, connection
from django.test import Client, TransactionTestCase, override_settings
from ledger import services as ledger

from tests.fixtures import fixture_factory

API = '/api/partner'
KEY = {'X-Api-Key': 'synthetic-route-key'}
CARD = '4000000000000001'
BUY = {'buyerEmail': ' Buyer@Example.test ', 'cardNumber': CARD}


@override_settings(CAT_PARTNER_KEY=KEY['X-Api-Key'])
class PartnerRouteTests(TransactionTestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.event = fixture_factory('event', status=Event.Status.PUBLISHED, capacity=1)

    def buy(self, event_id, body=BUY, headers=KEY):
        return self.client.post(
            f'{API}/events/{event_id}/purchases',
            body,
            content_type='application/json',
            headers=headers,
        )

    def assert_error(self, response, status, error):
        self.assertEqual(response.status_code, status)
        self.assertEqual(response['Content-Type'], 'application/json')
        self.assertEqual(response.json(), {'error': error})

    def test_a21_lists_published_events_including_sold_out_with_exact_fields(self):
        sold_out = fixture_factory(
            'event', status=Event.Status.PUBLISHED, name='Sold out', capacity=1, price_cents=2450
        )
        ledger.reserve(sold_out.pk, ledger.PartnerBuyer('fixture@example.test'), CARD)
        fixture_factory('event', status=Event.Status.DRAFT)
        fixture_factory('event', status=Event.Status.CANCELLED)

        response = self.client.get(f'{API}/events', headers=KEY)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/json')
        rows = response.json()
        self.assertIsInstance(rows, list)
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            {UUID(row['id']): row for row in rows},
            {
                self.event.pk: {
                    'id': str(self.event.pk),
                    'name': self.event.name,
                    'startsAt': self.event.starts_at.isoformat(),
                    'priceCents': 1000,
                    'availableSeats': 1,
                },
                sold_out.pk: {
                    'id': str(sold_out.pk),
                    'name': 'Sold out',
                    'startsAt': sold_out.starts_at.isoformat(),
                    'priceCents': 2450,
                    'availableSeats': 0,
                },
            },
        )
        for row in rows:
            self.assertIs(type(row['priceCents']), int)
            self.assertIs(type(row['availableSeats']), int)

    def test_a22_purchase_snapshot_and_error_precedence_without_extra_writes(self):
        user = fixture_factory('participant', email='buyer@example.test')
        draft = fixture_factory('event', status=Event.Status.DRAFT)
        cancelled = fixture_factory('event', status=Event.Status.CANCELLED)
        missing = uuid4()
        malformed = 'not-a-uuid'
        invalid_email = {**BUY, 'buyerEmail': 'invalid-email'}
        invalid_card = {**BUY, 'cardNumber': CARD[:-1]}

        response = self.buy(
            self.event.pk, {**BUY, 'role': 'organizer', 'participantId': str(user.pk)}
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response['Content-Type'], 'application/json')
        result = response.json()
        self.assertEqual(set(result), {'ticketId', 'code', 'status'})
        self.assertEqual(result['status'], 'pending')
        self.assertRegex(result['code'], r'\A[A-Z0-9]{12}\Z')
        ticket = Ticket.objects.get(pk=UUID(result['ticketId']))
        self.assertEqual(ticket.code, result['code'])
        self.assertEqual(ticket.event_id, self.event.pk)
        self.assertEqual(ticket.status, 'pending')
        self.assertEqual(ticket.channel, 'partner')
        self.assertEqual(ticket.buyer_email, user.email)
        self.assertIsNone(ticket.participant_id)

        self.assert_error(self.buy(missing, b'{', headers={}), 401, 'unauthorized')
        self.assert_error(self.buy(self.event.pk, b'{', headers={}), 401, 'unauthorized')
        for event_id in (missing, malformed, self.event.pk):
            for bad in (b'{', invalid_email, invalid_card):
                with self.subTest(event_id=event_id):
                    self.assert_error(self.buy(event_id, bad), 422, 'invalid_request')
        for event_id in (draft.pk, cancelled.pk, missing, malformed):
            with self.subTest(event_id=event_id):
                self.assert_error(self.buy(event_id), 404, 'event_not_available')
        self.assert_error(self.buy(self.event.pk), 409, 'sold_out')
        self.assertEqual(Ticket.objects.count(), 1)
        self.assertEqual(PaymentJob.objects.count(), 1)
        self.assertEqual(PaymentJob.objects.get(ticket=ticket).state, 'queued')

    def test_a23_reads_both_channels_and_rejects_missing_or_invalid_key_on_all_routes(self):
        user = fixture_factory('participant')
        event = fixture_factory('event', status=Event.Status.PUBLISHED, capacity=2)
        from_web = ledger.reserve(event.pk, ledger.WebBuyer(user.pk, user.email), CARD)
        from_partner = ledger.reserve(event.pk, ledger.PartnerBuyer('fixture@example.test'), CARD)

        for ticket in (from_web, from_partner):
            with self.subTest(ticket_id=ticket.id):
                response = self.client.get(f'{API}/tickets/{ticket.id}', headers=KEY)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response['Content-Type'], 'application/json')
                body = response.json()
                self.assertEqual(
                    body,
                    {
                        'ticketId': str(ticket.id),
                        'code': ticket.code,
                        'eventId': str(event.pk),
                        'status': 'pending',
                        'checkedIn': False,
                    },
                )
                self.assertRegex(body['code'], r'\A[A-Z0-9]{12}\Z')
                self.assertIs(body['checkedIn'], False)

        for ticket_id in (uuid4(), 'not-a-uuid'):
            response = self.client.get(f'{API}/tickets/{ticket_id}', headers=KEY)
            self.assert_error(response, 404, 'ticket_not_found')

        self.client.force_login(user)
        for headers in ({}, {'X-Api-Key': 'wrong'}):
            for response in (
                self.client.get(f'{API}/events', headers=headers),
                self.buy(event.pk, b'{', headers=headers),
                self.client.get(f'{API}/tickets/{from_web.id}', headers=headers),
            ):
                self.assert_error(response, 401, 'unauthorized')

    def test_a22_storage_failure_rolls_back_and_returns_generic_json(self):
        def fail_job_insert(execute, sql, params, many, context):
            if 'INSERT INTO "coredata_paymentjob"' in sql:
                raise OperationalError('private fixture detail')
            return execute(sql, params, many, context)

        with connection.execute_wrapper(fail_job_insert):
            response = self.buy(self.event.pk)

        self.assert_error(response, 500, 'internal_error')
        self.assertEqual(Ticket.objects.count(), 0)
        self.assertEqual(PaymentJob.objects.count(), 0)

    def test_fixed_routes_preserve_method_and_trailing_slash_contract(self):
        purchase = f'{API}/events/{self.event.pk}/purchases'
        ticket = f'{API}/tickets/{uuid4()}'
        events = f'{API}/events'

        self.assert_error(self.client.get(purchase, headers=KEY), 405, 'method_not_allowed')
        for url in (ticket, events):
            self.assert_error(
                self.client.post(url, b'{', content_type='application/json'),
                401,
                'unauthorized',
            )
            self.assert_error(
                self.client.post(url, b'{', content_type='application/json', headers=KEY),
                405,
                'method_not_allowed',
            )
        for url in (purchase, ticket, events):
            self.assertEqual(self.client.get(f'{url}/', headers=KEY).status_code, 404)
        self.assertFalse(Ticket.objects.exists())
