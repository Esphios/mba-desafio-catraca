from accounts.models import User
from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.test import Client, TestCase, override_settings

from tests.fixtures import fixture_factory

SIGNUP = '/conta/cadastro/'
LOGIN = '/conta/entrar/'
LOGOUT = '/conta/sair/'
PARTICIPANT = '/fixture/participante/'


@override_settings(ROOT_URLCONF='tests.identity_urls')
class IdentitySecurityTests(TestCase):
    email = 'person@example.test'
    password = 'synthetic-password-903'

    @classmethod
    def setUpTestData(cls):
        cls.participant = fixture_factory('participant', email=cls.email, password=cls.password)
        cls.owner = fixture_factory('organizer', password=cls.password)
        cls.other_organizer = fixture_factory('organizer', password=cls.password)
        cls.event = fixture_factory('event', owner=cls.owner, name='Evento protegido')

    def csrf_header(self, client):
        return {'X-CSRFToken': client.cookies[settings.CSRF_COOKIE_NAME].value}

    def open_form(self, client, path):
        form = client.get(path)
        self.assertContains(form, 'name="csrfmiddlewaretoken"')
        return self.csrf_header(client)

    def login(self, client, email=None):
        response = client.post(
            LOGIN,
            {'email': email or self.email, 'password': self.password},
            headers=self.open_form(client, LOGIN),
        )
        self.assertRedirects(response, '/', fetch_redirect_response=False)

    def test_TEST_A30_public_posts_require_csrf_and_rejections_do_not_log_credentials(self):
        client = Client(enforce_csrf_checks=True)
        self.open_form(client, SIGNUP)
        signup_email = 'new-identity@example.test'
        with self.assertLogs('django.security.csrf', level='WARNING') as log:
            signup = client.post(
                SIGNUP, {'name': 'Pessoa', 'email': signup_email, 'password': self.password}
            )
            login = client.post(LOGIN, {'email': self.email, 'password': self.password})

        self.assertEqual(signup.status_code, 403)
        self.assertEqual(login.status_code, 403)
        self.assertFalse(User.objects.filter(email=signup_email).exists())
        self.assertNotIn(settings.SESSION_COOKIE_NAME, client.cookies)
        outputs = [signup.content.decode(), login.content.decode(), *log.output]
        for secret in (self.password, self.email, signup_email):
            self.assertTrue(all(secret not in output for output in outputs))

    def test_TEST_A30_signup_admin_fields_do_not_change_participant_role(self):
        client = Client(enforce_csrf_checks=True)
        email = 'public-signup@example.test'
        registered = client.post(
            SIGNUP,
            {
                'name': 'Pessoa',
                'email': email,
                'password': self.password,
                'role': 'organizer',
                'is_staff': 'true',
                'is_superuser': 'true',
                'owner_id': str(self.owner.pk),
            },
            headers=self.open_form(client, SIGNUP),
        )
        self.assertRedirects(registered, LOGIN)
        user = User.objects.get(email=email)
        self.assertEqual(user.role, User.Role.PARTICIPANT)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

    def test_TEST_A30_existing_session_is_rotated_on_login(self):
        client = Client(enforce_csrf_checks=True)
        prelogin = client.session
        prelogin['test_marker'] = True
        prelogin.save()
        cookie_name = settings.SESSION_COOKIE_NAME
        previous = client.cookies[cookie_name].value
        self.login(client)
        self.assertTrue(client.cookies[cookie_name].value != previous)
        self.assertEqual(client.session[SESSION_KEY], str(self.participant.pk))

        replay = Client()
        replay.cookies[cookie_name] = previous
        self.assertRedirects(
            replay.get(PARTICIPANT), f'{LOGIN}?next={PARTICIPANT}', fetch_redirect_response=False
        )

    def test_TEST_A30_logout_requires_csrf_and_revokes_authenticated_cookie(self):
        client = Client(enforce_csrf_checks=True)
        self.login(client)
        cookie_name = settings.SESSION_COOKIE_NAME
        active_cookie = client.cookies[cookie_name].value

        self.assertEqual(client.post(LOGOUT).status_code, 403)
        self.assertEqual(client.get(PARTICIPANT).status_code, 200)
        self.assertRedirects(
            client.post(LOGOUT, headers=self.csrf_header(client)),
            '/',
            fetch_redirect_response=False,
        )
        self.assertFalse(client.cookies[cookie_name].value)

        replay = Client()
        replay.cookies[cookie_name] = active_cookie
        self.assertRedirects(
            replay.get(PARTICIPANT), f'{LOGIN}?next={PARTICIPANT}', fetch_redirect_response=False
        )

    def test_TEST_A30_only_local_path_is_used_after_login(self):
        targets = (
            ('https://outside.invalid/return', '/'),
            ('//outside.invalid/return', '/'),
            ('///outside.invalid/return', '/'),
            ('/\\outside.invalid/return', '/'),
            ('/fixture/participante/?source=login', '/fixture/participante/?source=login'),
        )
        for target, destination in targets:
            with self.subTest(target=target):
                client = Client(enforce_csrf_checks=True)
                page = client.get(LOGIN, {'next': target})
                self.assertEqual(page.context['next'], destination)
                response = client.post(
                    LOGIN,
                    {'email': self.email, 'password': self.password, 'next': target},
                    headers=self.csrf_header(client),
                )
                self.assertRedirects(response, destination, fetch_redirect_response=False)

    def test_TEST_A30_form_errors_escape_name_and_omit_password(self):
        client = Client(enforce_csrf_checks=True)
        markup = '<script>alert("marca")</script>'
        signup = client.post(
            SIGNUP,
            {'name': markup, 'email': 'invalid', 'password': self.password},
            headers=self.open_form(client, SIGNUP),
        )
        self.assertContains(signup, '&lt;script&gt;alert(&quot;marca&quot;)&lt;/script&gt;')
        self.assertNotContains(signup, markup)
        self.assertTrue(self.password not in signup.content.decode())

        invalid_password = 'synthetic-wrong-password'
        login = client.post(
            LOGIN,
            {'email': self.email, 'password': invalid_password},
            headers=self.open_form(client, LOGIN),
        )
        self.assertEqual(login.status_code, 200)
        self.assertTrue(invalid_password not in login.content.decode())

    def test_TEST_A30_only_owner_with_csrf_can_change_protected_fixture(self):
        path = f'/fixture/gestao/{self.event.pk}/'
        owner = Client(enforce_csrf_checks=True)
        self.login(owner, self.owner.email)
        payload = {'name': 'Mudança válida', 'owner_id': str(self.other_organizer.pk)}
        self.assertEqual(owner.post(path, payload).status_code, 403)

        outsider = Client(enforce_csrf_checks=True)
        self.login(outsider, self.other_organizer.email)
        outside_header = self.csrf_header(outsider)
        forged = {'name': 'Mudança forjada', 'owner_id': str(self.owner.pk)}
        self.assertEqual(outsider.post(path, forged, headers=outside_header).status_code, 404)
        self.event.refresh_from_db()
        self.assertEqual(self.event.name, 'Evento protegido')
        self.assertEqual(self.event.owner_id, self.owner.pk)

        owner_header = self.csrf_header(owner)
        self.assertContains(owner.post(path, payload, headers=owner_header), 'Mudança válida')
        self.event.refresh_from_db()
        self.assertEqual(self.event.name, 'Mudança válida')
        self.assertEqual(self.event.owner_id, self.owner.pk)
