#!/usr/bin/env python3
"""Exercise F03 ownership and the foundation clock in a disposable demo using Chromium."""

import argparse
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from playwright.sync_api import Error, expect, sync_playwright

LIST = '/gestao/eventos/'
CREATE = f'{LIST}novo/'
LOGIN = '/conta/entrar/'
UI_ZONE = ZoneInfo('America/Sao_Paulo')


def login(page, url, organizer):
    readme = Path(__file__).resolve().parents[1] / 'README.md'
    row = next(
        line
        for line in readme.read_text(encoding='utf-8').splitlines()
        if line.startswith(f'| Organizador {organizer} |')
    )
    _, email, password = (value.strip() for value in row.split('|')[1:4])
    try:
        page.goto(url + LIST)
        page.get_by_label('E-mail', exact=True).fill(email)
        page.get_by_label('Senha', exact=True).fill(password)
        page.get_by_role('button', name='Entrar', exact=True).click()
        expect(page).to_have_url(url + LIST)
    except (Error, AssertionError):
        raise RuntimeError(
            f'Não foi possível entrar com o organizador sintético {organizer}.'
        ) from None


def fields(page):
    return {
        field: page.get_by_label(label, exact=True)
        for field, label in (
            ('name', 'Nome'),
            ('venue', 'Local'),
            ('starts_at', 'Início'),
            ('capacity', 'Lotação'),
            ('price', 'Preço'),
        )
    }


def submit_draft(page, url, data):
    page.goto(url + CREATE)
    for name, field in fields(page).items():
        field.fill(data[name])
    page.get_by_role('button', name='Criar evento', exact=True).click()


def screenshot(page, evidence, name):
    page.screenshot(path=str(evidence / f'{name}.png'), full_page=True)


def assert_draft(page, manage_url, data):
    expect(page).to_have_url(manage_url)
    expect(page.get_by_test_id('event-management')).to_be_visible()
    expect(page.get_by_test_id('event-state')).to_have_text('Rascunho')
    for field, locator in fields(page).items():
        expect(locator).to_have_value(data[field])


def run(url, evidence):
    evidence.mkdir(parents=True, exist_ok=False)
    nonce = uuid4().hex[:8]
    now = datetime.now(UI_ZONE).replace(second=23, microsecond=0)
    past = (now - timedelta(days=1)).strftime('%Y-%m-%dT%H:%M:%S')
    future = (now + timedelta(days=1)).strftime('%Y-%m-%dT%H:%M:%S')
    data_a = {
        'name': f'Evento X03 A {nonce}',
        'venue': 'Galpão A',
        'starts_at': future,
        'capacity': '5',
        'price': '123,45',
    }
    data_b = data_a | {'name': f'Evento X03 B {nonce}', 'venue': 'Galpão B', 'capacity': '4'}

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context_a = browser.new_context()
        context_b = browser.new_context()
        try:
            a = context_a.new_page()
            b = context_b.new_page()
            login(a, url, 'A')
            login(b, url, 'B')
            invalid_name = f'Evento X02 vencido {nonce}'
            with a.expect_response(lambda response: response.request.method == 'POST') as submitted:
                submit_draft(a, url, data_a | {'name': invalid_name, 'starts_at': past})
            assert submitted.value.status == 422
            expect(a.get_by_test_id('event-management')).to_have_count(0)
            expect(a.get_by_text('Informe um início válido e no futuro.')).to_be_visible()
            screenshot(a, evidence, 'x02-past-rejected')
            a.goto(url + LIST)
            expect(a.get_by_text(invalid_name, exact=True)).to_have_count(0)

            submit_draft(a, url, data_a)
            manage_a = a.url
            UUID(manage_a.removeprefix(url + LIST).rstrip('/'))
            assert_draft(a, manage_a, data_a)
            screenshot(a, evidence, 'x02-future-draft-a')
            print('X02 — POST vencido retornou 422. POST futuro criou rascunho.', flush=True)

            submit_draft(b, url, data_b)
            manage_b = b.url
            assert_draft(b, manage_b, data_b)
            b.goto(url + LIST)
            expect(b.get_by_role('link', name=data_b['name'], exact=True)).to_be_visible()
            expect(b.get_by_text(data_a['name'], exact=True)).to_have_count(0)
            screenshot(b, evidence, 'x03-own-list-b')
            csrf = b.locator('input[name=csrfmiddlewaretoken]').first.input_value()
            response = b.goto(manage_a)
            assert response is not None and response.status == 404
            body = response.body()
            expect(b.get_by_test_id('event-management')).to_have_count(0)
            expect(b.get_by_text(data_a['name'], exact=True)).to_have_count(0)
            screenshot(b, evidence, 'x03-foreign-404-b')

            for action, form in (
                ('editar/', data_a | {'name': 'Alteração indevida', 'capacity': '9'}),
                ('publicar/', {}),
            ):
                denied = context_b.request.post(
                    manage_a + action,
                    form=form,
                    headers={'X-CSRFToken': csrf},
                    max_redirects=0,
                )
                assert denied.status == 404 and denied.body() == body
            a.goto(manage_a)
            assert_draft(a, manage_a, data_a)
            screenshot(a, evidence, 'x03-owner-unchanged-a')
            print(
                'X03 — B viu o próprio evento. GET, edição e publicação de A retornaram 404. A permaneceu intacto.',
                flush=True,
            )

            with a.expect_response(
                lambda response: response.url == url + '/conta/sair/'
            ) as logged_out:
                a.get_by_role('button', name='Sair', exact=True).click()
            assert logged_out.value.status == 302
            a.goto(manage_a)
            expect(a).to_have_url(f'{url}{LOGIN}?next={manage_a.removeprefix(url)}')
            expect(a.get_by_role('button', name='Entrar', exact=True)).to_be_visible()
            screenshot(a, evidence, 'f02-logout-protected-route')
            print('F02 — Sair retornou 302 e protegeu novamente a URL de gestão.', flush=True)
        finally:
            context_a.close()
            context_b.close()
            browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--web', required=True, help='URL base do demo')
    parser.add_argument(
        '--evidence', required=True, type=Path, help='Novo diretório de screenshots'
    )
    args = parser.parse_args()
    run(args.web.rstrip('/'), args.evidence)


if __name__ == '__main__':
    main()
