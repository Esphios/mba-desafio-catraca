from io import StringIO

from accounts.access import require_organizer, require_participant
from accounts.models import User
from catraca_platform.management.commands.seed_demo import SEED_IDENTITIES
from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.core.management import call_command
from django.test import Client, TestCase

LOGIN = '/conta/entrar/'
SEED_ROLES = {
    'gestao.a@example.test': User.Role.ORGANIZER,
    'gestao.b@example.test': User.Role.ORGANIZER,
    'pessoa@example.test': User.Role.PARTICIPANT,
}


class SeedIdentityTests(TestCase):
    def test_TEST_X01_reseed_preserves_ids_roles_and_http_login(self):
        self.assertFalse(User.objects.exists())
        call_command('seed_demo', stdout=StringIO())
        original = self.identities()
        self.assertEqual({email: role for email, (_, role) in original.items()}, SEED_ROLES)
        self.assertEqual(len({identity_id for identity_id, _ in original.values()}), 3)

        for _ in range(2):
            call_command('seed_demo', stdout=StringIO())
            self.assertEqual(self.identities(), original)

        for identity in SEED_IDENTITIES:
            email = identity['email']
            with self.subTest(email=email):
                client = Client(enforce_csrf_checks=True)
                self.assertContains(client.get(LOGIN), 'name="csrfmiddlewaretoken"')
                response = client.post(
                    LOGIN,
                    {'email': email, 'password': identity['password']},
                    headers={'X-CSRFToken': client.cookies[settings.CSRF_COOKIE_NAME].value},
                )
                self.assertRedirects(response, '/', fetch_redirect_response=False)
                identity_id, role = original[email]
                self.assertEqual(client.session[SESSION_KEY], str(identity_id))

                request_user = client.get(LOGIN).wsgi_request.user
                guard = require_organizer if role == User.Role.ORGANIZER else require_participant
                actor = guard(request_user)
                self.assertEqual((actor.id, actor.role, actor.email), (identity_id, role, email))

    def identities(self):
        return {user.email: (user.id, user.role) for user in User.objects.all()}
