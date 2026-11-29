from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import UUID

from accounts.access import require_organizer
from catalog import services as catalog
from coredata.models import Event, PaymentJob, Ticket
from django.db import connection
from django.test import Client, TransactionTestCase, override_settings
from ledger import services as ledger

from tests.fixtures import fixture_factory

API = '/api/partner'
KEY = {'X-Api-Key': 'synthetic-cross-channel-key'}
CARD = '4000000000000001'


@override_settings(CAT_PARTNER_KEY=KEY['X-Api-Key'])
class PartnerCrossChannelTests(TransactionTestCase):
    def catalog(self):
        response = self.client.get(f'{API}/events', headers=KEY)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/json')
        return {row['id']: row for row in response.json()}

    def assert_catalog_event(self, event, available):
        listing = self.catalog()
        self.assertIn(str(event.pk), listing)
        self.assertEqual(
            listing[str(event.pk)],
            {
                'id': str(event.pk),
                'name': event.name,
                'startsAt': event.starts_at.isoformat(),
                'priceCents': event.price_cents,
                'availableSeats': available,
            },
        )

    def test_x09_publication_edit_and_cancelled_fixture_drive_partner_projection(self):
        event = fixture_factory('event', capacity=2, price_cents=1000)
        actor = require_organizer(event.owner)
        self.assertNotIn(str(event.pk), self.catalog())

        published = catalog.publish_event(actor, event.pk)
        self.assert_catalog_event(published, 2)
        ledger.reserve(event.pk, ledger.PartnerBuyer('fixture@example.test'), CARD)
        self.assert_catalog_event(published, 1)

        edited = catalog.edit_event(
            actor,
            event.pk,
            catalog.EventEdit(
                'Edited show', event.venue, event.starts_at + timedelta(hours=1), 4, 2500
            ),
        )
        self.assert_catalog_event(edited, 3)

        # X09 uses a cancelled fixture. The cancellation command belongs to X15.
        Event.objects.filter(pk=event.pk).update(status=Event.Status.CANCELLED)
        self.assertNotIn(str(event.pk), self.catalog())
        self.assertEqual(Ticket.objects.get(event=event).price_cents, 1000)

    def test_x10_parallel_partner_purchases_share_capacity_and_read_web_fixture(self):
        participant = fixture_factory('participant')
        rounds = 10
        attempts = 6

        for index in range(rounds):
            with self.subTest(round=index + 1):
                event = fixture_factory('event', status=Event.Status.PUBLISHED, capacity=3)
                web = ledger.reserve(
                    event.pk, ledger.WebBuyer(participant.pk, participant.email), CARD
                )
                self.assert_catalog_event(event, 2)
                barrier = Barrier(attempts, timeout=10)

                def purchase(buyer_index, event_id=event.pk, ready=barrier):
                    try:
                        ready.wait()
                        response = Client(enforce_csrf_checks=True).post(
                            f'{API}/events/{event_id}/purchases',
                            {
                                'buyerEmail': f'load-{buyer_index}@example.test',
                                'cardNumber': CARD,
                            },
                            content_type='application/json',
                            headers=KEY,
                        )
                        return response.status_code, response.json()
                    finally:
                        connection.close()

                with ThreadPoolExecutor(max_workers=attempts) as workers:
                    results = list(workers.map(purchase, range(attempts)))
                self.assertEqual(Counter(status for status, _ in results), {202: 2, 409: 4})

                observed = {web.id: web.code}
                for status, body in results:
                    if status == 409:
                        self.assertEqual(body, {'error': 'sold_out'})
                    else:
                        self.assertEqual(set(body), {'ticketId', 'code', 'status'})
                        self.assertEqual(body['status'], 'pending')
                        identifier = UUID(body['ticketId'])
                        self.assertNotIn(identifier, observed)
                        observed[identifier] = body['code']

                self.assertEqual(len(set(observed.values())), 3)
                self.assertEqual(
                    dict(Ticket.objects.filter(event=event).values_list('pk', 'code')), observed
                )
                jobs = PaymentJob.objects.filter(ticket__event=event)
                self.assertEqual(set(jobs.values_list('ticket_id', flat=True)), set(observed))
                self.assertEqual(Ticket.objects.filter(event=event, channel='partner').count(), 2)
                self.assert_catalog_event(event, 0)
                for identifier, code in observed.items():
                    response = self.client.get(f'{API}/tickets/{identifier}', headers=KEY)
                    self.assertEqual(response.status_code, 200)
                    self.assertRegex(code, r'\A[A-Z0-9]{12}\Z')
                    self.assertEqual(
                        response.json(),
                        {
                            'ticketId': str(identifier),
                            'code': code,
                            'eventId': str(event.pk),
                            'status': 'pending',
                            'checkedIn': False,
                        },
                    )
