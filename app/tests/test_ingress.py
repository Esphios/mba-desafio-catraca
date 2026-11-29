from runpy import run_path
from types import SimpleNamespace

from django.conf import settings
from django.test import SimpleTestCase

pre_request = run_path(settings.BASE_DIR / 'gunicorn.conf.py')['pre_request']


class PartnerIngressTests(SimpleTestCase):
    def test_duplicate_partner_headers_never_reach_wsgi_as_joined_credentials(self):
        request = SimpleNamespace(
            headers=[
                ('X-API-KEY', 'fixture-one'),
                ('HOST', 'localhost'),
                ('X-Api-Key', 'fixture-two'),
            ]
        )

        pre_request(None, request)

        self.assertEqual(request.headers, [('HOST', 'localhost')])

    def test_single_partner_header_reaches_wsgi_unchanged(self):
        headers = [('X-API-KEY', 'fixture,with-comma'), ('HOST', 'localhost')]
        request = SimpleNamespace(headers=headers.copy())

        pre_request(None, request)

        self.assertEqual(request.headers, headers)
