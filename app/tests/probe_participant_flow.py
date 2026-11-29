"""Real F02, F03 and F04 flows exercised through F05 browser routes."""

import os
import re
from datetime import UTC, datetime, timedelta
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import UUID

from playwright.sync_api import expect


def _catalog_card(page, name):
    return page.get_by_test_id('event-card').filter(
        has=page.get_by_role('link', name=name, exact=True)
    )


def _open_catalog(page):
    response = page.goto('/')
    assert response and response.status == 200


def _create_and_publish(organizer, catalog, name):
    response = organizer.goto('/gestao/eventos/novo/')
    assert response and response.status == 200
    starts_at = (datetime.now(UTC) + timedelta(days=2)).strftime('%Y-%m-%dT%H:%M:%S')
    organizer.get_by_label('Nome', exact=True).fill(name)
    organizer.get_by_label('Início', exact=True).fill(starts_at)
    organizer.get_by_label('Local', exact=True).fill('Auditório de teste')
    organizer.get_by_label('Lotação', exact=True).fill('1')
    organizer.get_by_label('Preço', exact=True).fill('350,00')
    organizer.get_by_role('button', name='Criar evento', exact=True).click()
    expect(organizer.get_by_test_id('event-state')).to_have_text('Rascunho')
    management_path = urlsplit(organizer.url).path
    event_id = str(UUID(management_path.rstrip('/').rsplit('/', 1)[-1]))

    _open_catalog(catalog)
    expect(_catalog_card(catalog, name)).to_have_count(0)
    assert catalog.request.get(f'/eventos/{event_id}/').status == 404

    organizer.get_by_role('button', name='Publicar', exact=True).click()
    expect(organizer.get_by_test_id('event-state')).to_have_text('Publicado')
    _open_catalog(catalog)
    card = _catalog_card(catalog, name)
    expect(card).to_be_visible()
    expect(card.get_by_text('R$ 350,00', exact=True)).to_be_visible()
    expect(card.get_by_test_id('sold-out')).to_have_count(0)
    return {'id': event_id, 'name': name, 'management_path': management_path}


def _create_account(page, tag):
    _open_catalog(page)
    page.get_by_role('link', name='Criar conta', exact=True).click()
    email = f'f05-checkout-{tag}@example.test'
    password = os.environ['CAT_F05_PROBE_PASSWORD']
    page.get_by_label('Nome', exact=True).fill('Participante F05')
    page.get_by_label('E-mail', exact=True).fill(email)
    page.get_by_label('Senha', exact=True).fill(password)
    page.get_by_role('button', name='Criar conta', exact=True).click()
    expect(page).to_have_url(re.compile(r'/conta/entrar/$'))

    page.get_by_label('E-mail', exact=True).fill(email)
    page.get_by_label('Senha', exact=True).fill(password)
    page.get_by_role('button', name='Entrar', exact=True).click()
    expect(page.get_by_role('heading', name='Eventos', exact=True)).to_be_visible()


def _buy_and_observe_pending(page, event, suffix, evidence):
    page.get_by_role('link', name=event['name'], exact=True).click()
    page.get_by_label('Número do cartão', exact=True).fill(f'333333333333{suffix}')
    started = monotonic()
    with page.expect_response(
        lambda response: (
            response.request.method == 'POST'
            and response.url.endswith(f'/eventos/{event["id"]}/comprar/')
        )
    ) as post:
        page.get_by_test_id('purchase-submit').click()

    assert post.value.status == 302
    assert post.value.headers['location'] == '/meus-ingressos/'
    assert urlsplit(page.url).path == '/meus-ingressos/'
    rows = page.get_by_test_id('ticket-list').get_by_role('listitem')
    row = rows.filter(has=page.get_by_role('heading', name=event['name'], exact=True))
    status = row.get_by_test_id('ticket-status')
    first_status = status.inner_text(timeout=1_000)
    pending_after = monotonic() - started
    assert first_status == 'pendente', (suffix, 'first GET', first_status)
    if suffix == '0001':
        expect(rows).to_have_count(1)
    expect(page.get_by_role('status')).to_have_text('Compra registrada.')
    code = row.get_by_test_id('ticket-code').inner_text()
    assert re.fullmatch(r'[A-Z0-9]{12}', code)
    ticket_id = row.get_attribute('data-ticket-id')
    assert ticket_id and str(UUID(ticket_id)) == ticket_id
    proof = {'event_id': event['id'], 'ticket_id': ticket_id, 'code': code}
    print(
        f'{suffix} primeiro GET pendente em {pending_after:.3f} s após iniciar o POST.', flush=True
    )
    page.screenshot(path=evidence / f'{suffix}-pending.png')
    return row, proof, started


def _observe_terminal(page, row, proof, started, suffix, expected, deadline, evidence):
    status = row.get_by_test_id('ticket-status')
    while status.inner_text() != expected:
        assert monotonic() - started < deadline, (suffix, 'deadline', expected)
        sleep(0.15 if suffix == '0001' else 0.40)
        page.reload()
    elapsed = monotonic() - started
    assert elapsed <= deadline, (suffix, 'observed too late', elapsed)
    assert row.get_by_test_id('ticket-code').inner_text() == proof['code']
    assert row.get_attribute('data-ticket-id') == proof['ticket_id']
    print(f'{suffix} {expected} observado em {elapsed:.3f} s monotônicos.', flush=True)
    page.screenshot(path=evidence / f'{suffix}-{expected}.png')


def _edit_price(organizer, event):
    response = organizer.goto(event['management_path'])
    assert response and response.status == 200
    organizer.get_by_label('Preço', exact=True).fill('375,00')
    organizer.get_by_role('button', name='Salvar', exact=True).click()
    expect(organizer.get_by_text('R$ 375,00', exact=True)).to_be_visible()


def verify_catalog_and_worker(organizer, catalog, buyer, fixture, evidence):
    tag = fixture['tag']
    fast = _create_and_publish(organizer, catalog, f'Confirmação rápida {tag[:8]}')
    slow = _create_and_publish(organizer, catalog, f'Recusa lenta {tag[:8]}')
    cancelled = fixture['cancelled']
    expect(_catalog_card(catalog, cancelled['name'])).to_have_count(0)
    assert catalog.request.get(f'/eventos/{cancelled["id"]}/').status == 404
    expect(
        _catalog_card(catalog, fixture['purchase']['name']).get_by_test_id('sold-out')
    ).to_have_text('Ingressos esgotados')
    catalog.screenshot(path=evidence / 'catalog-published-and-sold-out.png')
    print(
        'X07 trouxe a publicação e a lotação à vitrine e manteve a fixture cancelada oculta.',
        flush=True,
    )

    _create_account(buyer, tag)
    fast_row, fast_proof, fast_started = _buy_and_observe_pending(buyer, fast, '0001', evidence)
    _observe_terminal(buyer, fast_row, fast_proof, fast_started, '0001', 'confirmado', 5, evidence)
    buyer.get_by_role('link', name='Ver eventos', exact=True).click()

    slow_row, slow_proof, slow_started = _buy_and_observe_pending(buyer, slow, '0004', evidence)
    _open_catalog(catalog)
    slow_card = _catalog_card(catalog, slow['name'])
    expect(slow_card.get_by_test_id('sold-out')).to_have_text('Ingressos esgotados')
    catalog.screenshot(path=evidence / '0004-catalog-sold-out.png')

    _edit_price(organizer, slow)
    _open_catalog(catalog)
    expect(slow_card.get_by_text('R$ 375,00', exact=True)).to_be_visible()
    expect(slow_card.get_by_test_id('sold-out')).to_have_text('Ingressos esgotados')
    _observe_terminal(buyer, slow_row, slow_proof, slow_started, '0004', 'recusado', 45, evidence)

    _open_catalog(catalog)
    expect(slow_card.get_by_test_id('sold-out')).to_have_count(0)
    expect(slow_card.get_by_text('R$ 375,00', exact=True)).to_be_visible()
    buyer.get_by_role('link', name='Ver eventos', exact=True).click()
    buyer.get_by_role('link', name=slow['name'], exact=True).click()
    expect(buyer.get_by_test_id('purchase-submit')).to_be_visible()
    expect(buyer.get_by_text('R$ 375,00', exact=True)).to_be_visible()
    buyer.screenshot(path=evidence / '0004-seat-reopened.png')
    print('X08 confirmou a vaga reaberta e o novo preço no catálogo e no detalhe.', flush=True)
    return {'0001': fast_proof, '0004': slow_proof}
