from accounts.models import User
from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.test import Client, TestCase

SIGNUP = '/conta/cadastro/'
LOGIN = '/conta/entrar/'
LOGOUT = '/conta/sair/'


class IdentityTests(TestCase):
    email = 'strasse@example.test'
    password = 'local-test-password-123'

    def test_TEST_A06_account_forms_render_exact_field_labels(self):
        for path, labels in ((SIGNUP, ('Nome', 'E-mail', 'Senha')), (LOGIN, ('E-mail', 'Senha'))):
            with self.subTest(path=path):
                page = self.client.get(path)
                self.assertEqual(page.status_code, 200)
                html = page.content.decode()
                for label in labels:
                    self.assertTrue(f'>{label}</label>' in html, f'Expected label {label!r}')

    def test_TEST_A06_signup_canonicalizes_email_and_hashes_participant_password(self):
        page = self.client.get(SIGNUP)
        self.assertContains(page, 'Criar conta')

        response = self.client.post(
            SIGNUP,
            {'name': 'Pessoa', 'email': '  Straße@EXAMPLE.TEST  ', 'password': self.password},
        )
        self.assertRedirects(response, LOGIN)
        user = User.objects.get()
        self.assertTrue(user.check_password(self.password))
        self.assertFalse(user.password == self.password)
        self.assertEqual((user.email, user.role), (self.email, User.Role.PARTICIPANT))

        duplicate = self.client.post(
            SIGNUP,
            {'name': 'Outra pessoa', 'email': 'STRASSE@example.test', 'password': self.password},
        )
        self.assertEqual(duplicate.status_code, 200)
        self.assertTrue(duplicate.context['form'].has_error('email'))
        self.assertEqual(User.objects.count(), 1)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, self.client.cookies)

    def test_TEST_A06_invalid_signup_does_not_create_user(self):
        for overrides in (
            {'name': '   '},
            {'email': 'invalid-address'},
            {'email': 'ß' * 125 + '@example.test'},
            {'password': 'short'},
        ):
            with self.subTest(field=next(iter(overrides))):
                fields = {'name': 'Pessoa', 'email': self.email, 'password': self.password}
                response = self.client.post(SIGNUP, fields | overrides)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context['form'].has_error(next(iter(overrides))))
                self.assertFalse(User.objects.exists())

    def test_TEST_A06_login_validates_credentials_and_logout_revokes_session(self):
        user = User.objects.create_user(
            name='Pessoa', email=self.email, password=self.password, role=User.Role.PARTICIPANT
        )
        absent = self.client.post(
            LOGIN, {'email': 'missing@example.test', 'password': self.password}
        )
        incorrect = self.client.post(
            LOGIN, {'email': 'STRASSE@example.test', 'password': 'incorrect-password'}
        )
        self.assertEqual(absent.status_code, 200)
        self.assertEqual(incorrect.status_code, 200)
        errors = incorrect.context['form'].non_field_errors()
        self.assertTrue(errors)
        self.assertEqual(errors, absent.context['form'].non_field_errors())
        self.assertNotIn(settings.SESSION_COOKIE_NAME, self.client.cookies)

        response = self.client.post(
            LOGIN, {'email': '  Straße@EXAMPLE.TEST  ', 'password': self.password}
        )
        self.assertRedirects(response, '/', fetch_redirect_response=False)
        self.assertEqual(self.client.session[SESSION_KEY], str(user.id))

        cookie_name = settings.SESSION_COOKIE_NAME
        session_key = self.client.cookies[cookie_name].value
        self.assertEqual(self.client.get(LOGOUT).status_code, 405)
        self.assertRedirects(self.client.post(LOGOUT), '/', fetch_redirect_response=False)

        replay = Client()
        replay.cookies[cookie_name] = session_key
        replay_response = replay.get(LOGIN)
        self.assertContains(replay_response, 'Entrar')
        self.assertFalse(replay_response.wsgi_request.user.is_authenticated)
        self.assertNotIn(SESSION_KEY, replay.session)
