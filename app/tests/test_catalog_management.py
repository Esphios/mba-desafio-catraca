from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import ModuleType
from unittest.mock import patch
from uuid import uuid4

from accounts.access import require_organizer
from accounts.web import organizer_required
from catalog import urls as catalog_urls
from catalog.services import public_catalog, public_detail
from coredata.models import Event
from django.conf import settings
from django.http import HttpResponse
from django.test import TestCase, override_settings
from django.urls import include, path, reverse
from django.views.decorators.http import require_POST

from tests.fixtures import fixture_factory

LIST_URL = '/gestao/eventos/'
CREATE_URL = '/gestao/eventos/novo/'
NOW = datetime(2030, 5, 15, 18, 30, tzinfo=UTC)
START = NOW + timedelta(days=1)
OPERATION_PARTIAL = 'tests/operation_fixture.html'


def snapshot_with_marker(actor, event_id):
    from catalog.management import basic_management_snapshot

    return replace(
        basic_management_snapshot(actor, event_id), name='Evento do provider configurado'
    )


@require_POST
@organizer_required
def operation_fixture(request, event_id, *, actor):
    return HttpResponse(f'URL de operação configurada: {event_id}')


app_name = 'fixture_operations'
urlpatterns = [path('inspecionar/', operation_fixture, name='inspect')]


class EventManagementTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organizer = fixture_factory('organizer')
        cls.other_organizer = fixture_factory('organizer')
        cls.event = fixture_factory(
            'event', owner=cls.organizer, name='Evento de A', starts_at=START
        )
        cls.foreign = fixture_factory('event', owner=cls.other_organizer, name='Evento de B')

    def setUp(self):
        self.client.force_login(self.organizer)
        self.url = f'{LIST_URL}{self.event.pk}/'
        self.data = {
            'name': 'Evento atualizado',
            'venue': 'Novo local',
            'starts_at': '2030-05-16T15:30:00',
            'capacity': '12',
            'price': '150,35',
        }
        self.enterContext(patch('catraca_platform.clock.clock_now', return_value=NOW))

    def test_a10_stable_management_list_and_publish_visibility(self):
        response = self.client.get(LIST_URL)
        self.assertContains(response, f'href="{self.url}"')
        self.assertContains(response, 'Evento de A')
        self.assertNotContains(response, 'Evento de B')
        self.assertContains(response, f'href="{CREATE_URL}"')

        response = self.client.get(self.url)
        self.assertContains(response, 'data-testid="event-management"')
        self.assertContains(response, 'Rascunho')
        self.assertContains(response, 'Publicar')
        self.assertContains(response, 'data-testid="metric-available">10</dd>')
        with override_settings(
            MANAGEMENT_PROVIDER='catalog.management.basic_management_snapshot',
            MANAGEMENT_PARTIAL=None,
            MANAGEMENT_OPERATIONS_URLCONF=None,
        ):
            self.assertNotContains(self.client.get(self.url), 'metric-')
        self.assertIsNone(public_detail(self.event.pk))

        self.assertRedirects(self.client.post(f'{self.url}publicar/'), self.url)
        response = self.client.get(self.url)
        self.assertContains(response, 'Publicado')
        self.assertNotContains(response, f'action="{self.url}publicar/"')
        self.assertEqual([event.id for event in public_catalog()], [str(self.event.pk)])

    def test_a10_create_and_edit_round_trip_sao_paulo_as_utc(self):
        response = self.client.post(CREATE_URL, self.data)
        created = Event.objects.get(name='Evento atualizado')
        url = f'{LIST_URL}{created.pk}/'
        self.assertRedirects(response, url)
        self.assertEqual(created.starts_at, START)
        self.assertEqual(created.starts_at.utcoffset(), timedelta(0))

        response = self.client.get(url)
        self.assertContains(response, 'Horário de São Paulo')
        self.assertContains(response, 'value="2030-05-16T15:30:00"')
        self.assertContains(response, 'R$ 150,35')
        self.assertRedirects(
            self.client.post(f'{url}editar/', self.data | {'venue': 'Sala nova'}), url
        )
        created.refresh_from_db()
        self.assertEqual(created.starts_at, START)
        self.assertEqual(created.venue, 'Sala nova')
        self.assertEqual(created.price_cents, 15_035)

    def test_foreign_and_missing_events_render_same_404_on_get_and_post(self):
        original = Event.objects.values().get(pk=self.foreign.pk)
        foreign_url = f'{LIST_URL}{self.foreign.pk}/'
        missing_url = f'{LIST_URL}{uuid4()}/'
        actions = (
            (self.client.get, '', {}),
            (self.client.post, 'editar/', self.data),
            (self.client.post, 'editar/', {}),
            (self.client.post, 'publicar/', {}),
        )
        for request, path_suffix, fields in actions:
            with self.subTest(method=request.__name__, path=path_suffix, data=bool(fields)):
                denied = request(f'{foreign_url}{path_suffix}', fields)
                missing = request(f'{missing_url}{path_suffix}', fields)
                self.assertEqual((denied.status_code, missing.status_code), (404, 404))
                self.assertEqual(denied.content, missing.content)
                self.assertNotIn(b'Evento de B', denied.content)
        self.assertEqual(Event.objects.values().get(pk=self.foreign.pk), original)

    def test_cancelled_management_hides_controls_and_direct_posts_do_not_mutate(self):
        Event.objects.filter(pk=self.event.pk).update(
            status=Event.Status.CANCELLED, cancelled_at=NOW
        )
        original = Event.objects.values().get(pk=self.event.pk)
        response = self.client.get(self.url)
        self.assertContains(response, 'Evento cancelado')
        self.assertNotContains(response, '<button type="submit">Salvar')
        self.assertNotContains(response, f'action="{self.url}publicar/"')
        for action in ('editar', 'publicar'):
            with self.subTest(action=action):
                response = self.client.post(f'{self.url}{action}/', self.data)
                self.assertContains(response, 'Evento cancelado', status_code=409)
        self.assertEqual(Event.objects.values().get(pk=self.event.pk), original)

    def test_basic_management_provider_queries_owner_and_event_once(self):
        from catalog.management import basic_management_snapshot

        with self.assertNumQueries(1):
            snapshot = basic_management_snapshot(require_organizer(self.organizer), self.event.pk)
        self.assertEqual((snapshot.id, snapshot.owner_id), (self.event.pk, self.organizer.pk))
        self.assertEqual(snapshot.name, self.event.name)
        self.assertTrue(snapshot.controls.can_edit)
        self.assertTrue(snapshot.controls.can_publish)

    def test_operations_slot_and_urls_use_configured_components(self):
        operation_url = f'{self.url}inspecionar/'
        self.assertEqual(self.client.post(operation_url).status_code, 404)
        templates = deepcopy(settings.TEMPLATES)
        templates[0]['APP_DIRS'] = False
        templates[0]['OPTIONS']['loaders'] = [
            (
                'django.template.loaders.locmem.Loader',
                {OPERATION_PARTIAL: '<p>Slot configurado para {{ event.name }}</p>'},
            ),
            'django.template.loaders.filesystem.Loader',
            'django.template.loaders.app_directories.Loader',
        ]
        with self.settings(
            TEMPLATES=templates,
            MANAGEMENT_PROVIDER=f'{__name__}.snapshot_with_marker',
            MANAGEMENT_PARTIAL=f'{__name__}.OPERATION_PARTIAL',
            MANAGEMENT_OPERATIONS_URLCONF=__name__,
        ):
            urlconf = ModuleType('configured_catalog_test_urls')
            urlconf.urlpatterns = [
                path('conta/', include('accounts.urls')),
                path('', include((catalog_urls.build_catalog_patterns(), 'catalog'))),
            ]
            with self.settings(ROOT_URLCONF=urlconf):
                response = self.client.get(self.url)
                self.assertContains(
                    response, 'Slot configurado para Evento do provider configurado'
                )
                self.assertNotContains(response, 'Evento de A')
                self.assertEqual(
                    reverse('catalog:fixture_operations:inspect', args=[self.event.pk]),
                    operation_url,
                )
                self.assertContains(
                    self.client.post(operation_url), f'URL de operação configurada: {self.event.pk}'
                )
