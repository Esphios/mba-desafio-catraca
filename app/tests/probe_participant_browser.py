"""Exercise the local F05 browser contract with isolated sessions and synthetic data."""

import json
import os
from pathlib import Path
from uuid import UUID

from playwright.sync_api import expect, sync_playwright
from probe_participant_flow import verify_catalog_and_worker

BASE_URL = 'http://127.0.0.1:8000'
CARD = '3333333333330003'
INVALID_CARD = '33333333333300037'
LABELS = {
    'pending': 'pendente',
    'confirmed': 'confirmado',
    'declined': 'recusado',
    'cancelled': 'cancelado',
    'refunded': 'estornado',
}


def _new_page(browser):
    return browser.new_context(base_url=BASE_URL).new_page()


def _login(browser, role, tag):
    page = _new_page(browser)
    assert page.goto('/conta/entrar/').status == 200
    page.get_by_label('E-mail', exact=True).fill(f'f05-{role}-{tag}@example.test')
    page.get_by_label('Senha', exact=True).fill(os.environ['CAT_F05_PROBE_PASSWORD'])
    page.get_by_role('button', name='Entrar', exact=True).click()
    expect(page.get_by_role('heading', name='Eventos', exact=True)).to_be_visible()
    return page


def _detail(event):
    return f'/eventos/{event["id"]}/'


def _post(page, event, card=CARD, *, csrf=True):
    fields = {'card_number': card}
    if csrf:
        token = page.locator('input[name="csrfmiddlewaretoken"]').first.get_attribute('value')
        assert token
        fields['csrfmiddlewaretoken'] = token
    return page.request.post(f'{_detail(event)}comprar/', form=fields, max_redirects=0)


def _rows(page):
    return page.get_by_test_id('ticket-list').get_by_role('listitem')


def _visible_ids(page):
    return set(_rows(page).evaluate_all('(rows) => rows.map((row) => row.dataset.ticketId)'))


def _verify_fixture_rows(page, fixture):
    owned = fixture['owned']
    url = f'/meus-ingressos/?participant_id={fixture["other_id"]}'
    assert page.goto(url).status == 200
    expect(_rows(page)).to_have_count(len(owned))
    assert _visible_ids(page) == {ticket['id'] for ticket in owned.values()}
    for status, ticket in owned.items():
        row = page.locator(f"""[data-ticket-id="{ticket['id']}"]""")
        expect(row.get_by_test_id('ticket-code')).to_have_text(ticket['code'])
        expect(row.get_by_test_id('ticket-status')).to_have_text(LABELS[status])
    content = page.content()
    for ticket in (fixture['other'], fixture['partner']):
        assert ticket['id'] not in content and ticket['code'] not in content
    print('A20: cinco rótulos exatos; UUIDs limitados ao participante da sessão.', flush=True)


def _verify_purchase_boundaries(browser, owner, fixture):
    event = fixture['purchase']
    visitor = _new_page(browser)
    assert visitor.goto(_detail(event)).status == 200
    expect(visitor.get_by_test_id('purchase-submit')).to_have_count(0)
    expect(visitor.get_by_role('link', name='Entrar para comprar', exact=True)).to_be_visible()
    assert visitor.goto('/meus-ingressos/').status == 200
    assert '/conta/entrar/?next=/meus-ingressos/' in visitor.url
    assert _post(visitor, event).status == 403

    organizer = _login(browser, 'organizer', fixture['tag'])
    assert organizer.goto(_detail(event)).status == 200
    expect(organizer.get_by_test_id('purchase-submit')).to_have_count(0)
    assert _post(organizer, event).status == 403
    assert organizer.goto('/meus-ingressos/').status == 403

    assert owner.goto(_detail(event)).status == 200
    expect(owner.get_by_test_id('purchase-submit')).to_be_visible()
    assert owner.request.get(f'{_detail(event)}comprar/').status == 405
    assert _post(owner, event, csrf=False).status == 403
    invalid = _post(owner, event, INVALID_CARD)
    assert invalid.status == 422
    assert 'Informe um cartão com 16 dígitos.' in invalid.text()
    assert INVALID_CARD not in invalid.text()
    cancelled = _post(owner, fixture['cancelled'])
    assert cancelled.status == 404 and fixture['cancelled']['name'] not in cancelled.text()
    print(
        'Browser: POST sem sessão, papel incorreto e sem CSRF 403; GET 405; PAN inválido 422; cancelado 404.',
        flush=True,
    )
    return visitor, organizer


def _verify_cross_session_purchase(browser, owner, fixture, evidence):
    event = fixture['purchase']
    other = _login(browser, 'other', fixture['tag'])
    assert other.goto(_detail(event)).status == 200
    expect(other.get_by_test_id('purchase-submit')).to_be_visible()

    owner.get_by_label('Número do cartão', exact=True).fill(CARD)
    owner.get_by_test_id('purchase-submit').click()
    expect(owner.get_by_role('heading', name='Meus ingressos', exact=True)).to_be_visible()
    row = _rows(owner).filter(has=owner.get_by_role('heading', name=event['name'], exact=True))
    expect(row.get_by_test_id('ticket-status')).to_have_text('pendente')
    ticket_id = row.get_attribute('data-ticket-id')
    assert ticket_id and str(UUID(ticket_id)) == ticket_id
    code = row.get_by_test_id('ticket-code').inner_text()
    assert CARD not in owner.content()
    owner.screenshot(path=evidence / 'owner-pending.png')

    sold_out = _post(other, event)
    assert sold_out.status == 409
    assert 'Ingressos esgotados' in sold_out.text() and CARD not in sold_out.text()
    assert other.goto(_detail(event)).status == 200
    expect(other.get_by_test_id('purchase-submit')).to_have_count(0)
    expect(other.get_by_test_id('sold-out')).to_have_text('Ingressos esgotados')
    other.screenshot(path=evidence / 'other-sold-out.png')

    assert other.goto(f'/meus-ingressos/?participant_id={fixture["owner_id"]}').status == 200
    assert _visible_ids(other) == {fixture['other']['id']}
    assert ticket_id not in other.content() and code not in other.content()
    assert other.goto(f'/meus-ingressos/{ticket_id}/').status == 404
    other.goto('/meus-ingressos/')
    other.screenshot(path=evidence / 'other-tickets.png')
    print('X06/A18: compra em uma sessão, 409 da última vaga e UUID ausente na outra.', flush=True)
    return {'id': ticket_id, 'code': code}


def main():
    evidence = Path('/evidence')
    fixture = json.loads((evidence / 'fixtures.json').read_text())
    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        owner = _login(browser, 'owner', fixture['tag'])
        _verify_fixture_rows(owner, fixture)
        visitor, organizer = _verify_purchase_boundaries(browser, owner, fixture)
        observed = _verify_cross_session_purchase(browser, owner, fixture, evidence)
        observed['payments'] = verify_catalog_and_worker(
            organizer, _new_page(browser), visitor, fixture, evidence
        )
    (evidence / 'observed.json').write_text(json.dumps(observed))


if __name__ == '__main__':
    main()
