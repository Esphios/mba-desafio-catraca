from uuid import uuid4

from catraca_platform.clock import clock_now
from coredata.models import Event, Ticket
from django.test import TransactionTestCase
from ledger.services import PartnerBuyer, reserve

from tests.fixtures import fixture_factory


class ParticipantCatalogTests(TransactionTestCase):
    def test_public_catalog_renders_empty_state(self):
        response = self.client.get('/')

        self.assertContains(response, 'Nenhum evento disponível.')
        self.assertNotContains(response, 'data-testid="event-card"')

    def test_a18_only_published_events_appear_including_sold_out(self):
        open_event = fixture_factory(
            'event',
            name='Evento com vaga',
            venue='Teatro Municipal',
            price_cents=35000,
            status=Event.Status.PUBLISHED,
            published_at=clock_now(),
        )
        full_event = fixture_factory(
            'event',
            name='Evento lotado',
            capacity=1,
            status=Event.Status.PUBLISHED,
            published_at=clock_now(),
        )
        draft = fixture_factory('event', name='Evento em rascunho')
        cancelled = fixture_factory(
            'event',
            name='Evento com cancelamento',
            status=Event.Status.CANCELLED,
            published_at=clock_now(),
            cancelled_at=clock_now(),
        )
        ticket = reserve(full_event.pk, PartnerBuyer('synthetic@example.test'), '0000000000000003')
        self.assertEqual(ticket.status, Ticket.Status.PENDING)

        response = self.client.get('/')
        self.assertContains(response, 'data-testid="event-card"', count=2)
        self.assertContains(response, open_event.name)
        self.assertContains(response, open_event.venue)
        self.assertContains(response, 'R$ 350,00')
        self.assertContains(response, 'datetime=')
        self.assertContains(response, f'href="/eventos/{open_event.pk}/"')
        self.assertContains(response, full_event.name)
        self.assertContains(response, 'data-testid="sold-out"', count=1)
        self.assertContains(response, 'Ingressos esgotados', count=1)
        self.assertNotContains(response, draft.name)
        self.assertNotContains(response, cancelled.name)

        response = self.client.get(f'/eventos/{full_event.pk}/')
        self.assertContains(response, full_event.name)
        self.assertContains(response, 'data-testid="sold-out"')
        self.assertContains(response, 'Ingressos esgotados')
        self.assertNotContains(response, 'data-testid="purchase-submit"')

        for hidden_id in (draft.pk, cancelled.pk, uuid4()):
            with self.subTest(hidden_id=hidden_id):
                self.assertEqual(self.client.get(f'/eventos/{hidden_id}/').status_code, 404)

    def test_available_detail_offers_login_with_safe_return(self):
        event = fixture_factory('event', status=Event.Status.PUBLISHED, published_at=clock_now())
        path = f'/eventos/{event.pk}/'

        response = self.client.get(path)

        self.assertContains(response, f'href="/conta/entrar/?next={path}"')
        self.assertNotContains(response, 'data-testid="sold-out"')
