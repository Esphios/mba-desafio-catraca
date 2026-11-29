import re
from uuid import uuid4

from catraca_platform.clock import clock_now
from coredata.models import Event, PaymentJob, Ticket
from django.test import Client, TransactionTestCase
from ledger.services import PartnerBuyer, reserve

from tests.fixtures import fixture_factory


class ParticipantPurchaseTests(TransactionTestCase):
    def setUp(self):
        self.participant = fixture_factory('participant')
        self.other = fixture_factory('participant')
        self.event = fixture_factory(
            'event', capacity=1, status=Event.Status.PUBLISHED, published_at=clock_now()
        )
        self.detail = f'/eventos/{self.event.pk}/'
        self.purchase = f'{self.detail}comprar/'

    def post_purchase(self, client, card_number='0000000000000001', **extra):
        return client.post(
            self.purchase,
            {'card_number': card_number, **extra},
            HTTP_X_CSRFTOKEN=client.cookies['csrftoken'].value,
            HTTP_X_PARTICIPANT_ID=str(self.other.pk),
            HTTP_X_EMAIL=self.other.email,
        )

    def test_a19_purchase_redirects_to_real_pending_ticket_for_session(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.participant)
        response = client.get(self.detail)
        self.assertContains(response, 'data-testid="purchase-submit"')
        self.assertContains(response, 'Número do cartão')

        response = self.post_purchase(
            client, participant_id=str(self.other.pk), email=self.other.email, role='organizer'
        )

        self.assertRedirects(response, '/meus-ingressos/', fetch_redirect_response=False)
        ticket = Ticket.objects.get(event=self.event)
        self.assertEqual(ticket.participant_id, self.participant.pk)
        self.assertEqual(ticket.buyer_email, self.participant.email)
        self.assertEqual(ticket.channel, Ticket.Channel.WEB)
        self.assertEqual(ticket.status, Ticket.Status.PENDING)
        self.assertEqual(PaymentJob.objects.get(ticket=ticket).state, PaymentJob.State.QUEUED)

        response = client.get('/meus-ingressos/')
        self.assertContains(response, 'Compra registrada.')
        self.assertContains(response, self.event.name)
        self.assertContains(response, 'data-testid="ticket-list"')
        self.assertContains(response, 'data-testid="ticket-status">pendente<')
        self.assertContains(response, f'data-testid="ticket-code">{ticket.code}<')
        self.assertNotContains(response, '0000000000000001')

    def test_a18_direct_purchase_for_taken_last_seat_is_rejected(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.participant)
        self.assertContains(client.get(self.detail), 'data-testid="purchase-submit"')
        reserve(self.event.pk, PartnerBuyer('a18@example.test'), '0000000000000003')

        response = self.post_purchase(client)

        self.assertContains(response, 'Ingressos esgotados', count=1, status_code=409)
        self.assertContains(response, 'data-testid="sold-out"', status_code=409)
        self.assertNotContains(response, 'data-testid="purchase-submit"', status_code=409)
        self.assertEqual(Ticket.objects.filter(event=self.event).count(), 1)
        self.assertEqual(PaymentJob.objects.filter(ticket__event=self.event).count(), 1)

    def test_invalid_card_is_not_replayed(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.participant)
        client.get(self.detail)
        invalid_card = '98765432198765432'

        response = self.post_purchase(client, invalid_card)

        self.assertContains(response, 'Informe um cartão com 16 dígitos.', status_code=422)
        self.assertNotContains(response, invalid_card, status_code=422)
        self.assertContains(response, 'data-testid="purchase-submit"', status_code=422)
        self.assertFalse(Ticket.objects.exists())
        self.assertFalse(PaymentJob.objects.exists())

    def test_nonpublic_events_return_generic_not_found_for_purchase(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.participant)
        client.get(self.detail)
        draft = fixture_factory('event', name='Detalhe inédito')
        for event_id in (draft.pk, uuid4()):
            with self.subTest(event_id=event_id):
                response = client.post(
                    f'/eventos/{event_id}/comprar/',
                    {'card_number': '0000000000000001'},
                    HTTP_X_CSRFTOKEN=client.cookies['csrftoken'].value,
                )
                self.assertNotContains(response, draft.name, status_code=404)
        self.assertFalse(Ticket.objects.exists())
        self.assertFalse(PaymentJob.objects.exists())

    def test_a20_other_roles_cannot_purchase_even_with_valid_csrf(self):
        visitor = Client(enforce_csrf_checks=True)
        visitor.get('/conta/entrar/')
        self.assertRedirects(
            visitor.get('/meus-ingressos/'),
            '/conta/entrar/?next=/meus-ingressos/',
            fetch_redirect_response=False,
        )
        self.assertEqual(self.post_purchase(visitor).status_code, 403)

        organizer = Client(enforce_csrf_checks=True)
        organizer.force_login(fixture_factory('organizer'))
        self.assertNotContains(organizer.get(self.detail), 'data-testid="purchase-submit"')
        self.assertEqual(self.post_purchase(organizer).status_code, 403)
        self.assertEqual(organizer.get('/meus-ingressos/').status_code, 403)
        self.assertFalse(Ticket.objects.exists())
        self.assertFalse(PaymentJob.objects.exists())

    def test_participant_cannot_purchase_without_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.participant)
        client.get(self.detail)

        response = client.post(self.purchase, {'card_number': '0000000000000001'})

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Ticket.objects.exists())
        self.assertFalse(PaymentJob.objects.exists())

    def test_a20_tickets_use_identity_with_all_statuses_and_cancelled_event(self):
        published_event = fixture_factory(
            'event', capacity=10, status=Event.Status.PUBLISHED, published_at=clock_now()
        )
        cancelled_event = fixture_factory(
            'event',
            name='Evento histórico',
            status=Event.Status.CANCELLED,
            published_at=clock_now(),
            cancelled_at=clock_now(),
        )
        expected_labels = ('pendente', 'confirmado', 'recusado', 'cancelado', 'estornado')
        own_ids = set()
        for index, status in enumerate(Ticket.Status):
            event = cancelled_event if status == Ticket.Status.REFUNDED else published_event
            ticket = Ticket.objects.create(
                event=event,
                code=f'OWN{index:09d}',
                status=status,
                channel=Ticket.Channel.WEB,
                participant=self.participant,
                buyer_email='old-address@example.test',
                price_cents=event.price_cents,
            )
            own_ids.add(str(ticket.pk))
        other_ticket = Ticket.objects.create(
            event=published_event,
            code='OTHER0000000',
            status=Ticket.Status.CONFIRMED,
            channel=Ticket.Channel.WEB,
            participant=self.other,
            buyer_email=self.participant.email,
            price_cents=published_event.price_cents,
        )
        partner_ticket = Ticket.objects.create(
            event=published_event,
            code='PARTNER00000',
            status=Ticket.Status.CONFIRMED,
            channel=Ticket.Channel.PARTNER,
            buyer_email=self.participant.email,
            price_cents=published_event.price_cents,
        )
        self.client.force_login(self.participant)

        response = self.client.get(f'/meus-ingressos/?participant_id={self.other.pk}')

        self.assertEqual(response.status_code, 200)
        rendered_ids = re.findall(r'data-ticket-id="([^"]+)"', response.content.decode())
        self.assertEqual(set(rendered_ids), own_ids)
        self.assertEqual(len(rendered_ids), len(own_ids))
        self.assertContains(response, cancelled_event.name)
        for index, label in enumerate(expected_labels):
            self.assertContains(response, f'data-testid="ticket-status">{label}<', count=1)
            self.assertContains(response, f'data-testid="ticket-code">OWN{index:09d}<', count=1)
        self.assertNotContains(response, other_ticket.code)
        self.assertNotContains(response, partner_ticket.code)
        self.assertEqual(self.client.get(f'/meus-ingressos/{other_ticket.pk}/').status_code, 404)

        self.client.force_login(self.other)
        response = self.client.get('/meus-ingressos/')
        self.assertContains(response, f'data-ticket-id="{other_ticket.pk}"', count=1)
        self.assertContains(response, other_ticket.code)
        self.assertNotContains(response, 'OWN000000000')
        self.assertNotContains(response, partner_ticket.code)
