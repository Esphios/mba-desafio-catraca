"""Run this LiveServerTestCase explicitly in the pinned Playwright browser image."""

import os
from pathlib import Path

from catalog.services import public_catalog, public_detail
from coredata.models import Event
from django.test import LiveServerTestCase, override_settings
from playwright.sync_api import expect, sync_playwright

from tests.fixtures import fixture_factory
from tests.test_operations_support import make_ticket, operation_hooks


@override_settings(STATIC_URL='/static/')
class ManagementBrowserProbe(LiveServerTestCase):
    def test_a28_management_access_and_direct_posts(self):
        self.enterContext(operation_hooks())
        password = 'A28-local-fixture!'
        owner, outsider, participant = [
            fixture_factory(role, password=password)
            for role in ('organizer', 'organizer', 'participant')
        ]
        event = fixture_factory(
            'event', owner=owner, status=Event.Status.PUBLISHED, name='Evento A28'
        )
        ticket = make_ticket(event, 'confirmed')
        route = f'/gestao/eventos/{event.pk}/'
        url = self.live_server_url + route
        output_dir = os.environ.get('CAT_BROWSER_ARTIFACTS')

        def screenshot(page, name):
            if output_dir:
                page.screenshot(path=Path(output_dir) / f'{name}.png', full_page=True)

        self.assertIn(str(event.pk), [item.id for item in public_catalog()])
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            print(f'A28/X11/X12 Chromium {browser.version}')
            for label, user, denial in (
                ('organizer-b', outsider, 404),
                ('participant', participant, 403),
                ('anonymous', None, 403),
                ('owner', owner, None),
            ):
                context = browser.new_context()
                page = context.new_page()
                page.goto(self.live_server_url + '/conta/entrar/?next=' + route)
                if user:
                    page.get_by_label('E-mail').fill(user.email)
                    page.get_by_label('Senha').fill(password)
                    page.get_by_role('button', name='Entrar').click()
                response = page.goto(url)
                if denial:
                    self.assertEqual(response.status, denial if user else 200)
                    if not user:
                        expect(page.get_by_role('button', name='Entrar')).to_be_visible()
                    expect(page.get_by_test_id('event-management')).to_have_count(0)
                    self.assertNotIn(event.name, page.content())
                    csrf = next(
                        cookie['value']
                        for cookie in context.cookies()
                        if cookie['name'] == 'csrftoken'
                    )
                    for action in ('entrada/', 'cancelar/'):
                        denied = context.request.post(
                            url + action,
                            form={
                                'csrfmiddlewaretoken': csrf,
                                'code': ticket.code,
                                'owner_id': str(owner.pk),
                            },
                            max_redirects=0,
                        )
                        self.assertEqual(denied.status, denial)
                        self.assertNotIn(ticket.code, denied.text())
                        self.assertNotIn(event.name, denied.text())
                        self.assertNotIn('metric-revenue', denied.text())
                    screenshot(page, label)
                else:
                    page.get_by_label('Código do ingresso').fill(ticket.code)
                    page.get_by_role('button', name='Validar entrada').click()
                    expect(page.get_by_test_id('admission-result')).to_have_text('Entrada liberada')
                    expect(page.get_by_test_id('metric-checkins')).to_have_text('1')
                    expect(page.get_by_test_id('metric-revenue')).to_have_text('R$ 10,00')
                    screenshot(page, 'owner-admitted')
                    page.get_by_role('button', name='Cancelar evento').click()
                    expect(page.get_by_test_id('event-state')).to_have_text('Evento cancelado')
                    expect(page.get_by_test_id('metric-refunded')).to_have_text('1')
                    expect(page.get_by_test_id('metric-confirmed')).to_have_text('0')
                    expect(page.get_by_label('Código do ingresso')).to_have_count(0)
                    csrf = next(
                        cookie['value']
                        for cookie in context.cookies()
                        if cookie['name'] == 'csrftoken'
                    )
                    fields = {
                        'csrfmiddlewaretoken': csrf,
                        'name': 'Alteração indevida',
                        'venue': 'Outro local',
                        'starts_at': event.starts_at.strftime('%Y-%m-%dT%H:%M'),
                        'capacity': '4',
                        'price': '75,00',
                    }
                    for action in ('editar/', 'publicar/'):
                        rejected = context.request.post(url + action, form=fields, max_redirects=0)
                        self.assertEqual(rejected.status, 409)
                    page.reload()
                    expect(page.get_by_role('heading', name=event.name)).to_be_visible()
                    expect(page.get_by_test_id('event-state')).to_have_text('Evento cancelado')
                    screenshot(page, 'owner-cancelled')
                print(
                    f'A28 browser session={label} GET={response.status} POST={denial or "owner actions completed"}'
                )
                context.close()
            browser.close()

        event.refresh_from_db()
        ticket.refresh_from_db()
        self.assertEqual((event.status, ticket.status), ('cancelled', 'refunded'))
        self.assertIsNotNone(ticket.checked_in_at)
        self.assertEqual((event.name, event.capacity, event.price_cents), ('Evento A28', 10, 1000))
        self.assertIsNone(public_detail(event.pk))
        self.assertNotIn(str(event.pk), [item.id for item in public_catalog()])
