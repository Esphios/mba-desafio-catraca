from uuid import uuid4

from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.test import Client, TestCase, override_settings

from tests.fixtures import fixture_factory

LOGIN = '/conta/entrar/'
PARTICIPANT = '/fixture/participante/'


@override_settings(ROOT_URLCONF='tests.identity_urls')
class AccessTests(TestCase):
    password = 'synthetic-identity-passphrase-123'

    @classmethod
    def setUpTestData(cls):
        cls.organizer_a = fixture_factory('organizer', password=cls.password)
        cls.organizer_b = fixture_factory('organizer', password=cls.password)
        cls.participant_a = fixture_factory('participant', password=cls.password)
        cls.participant_b = fixture_factory('participant', password=cls.password)
        cls.event_a = fixture_factory('event', owner=cls.organizer_a, name='Evento privado de A')
        cls.event_b = fixture_factory('event', owner=cls.organizer_b, name='Evento privado de B')

    def authenticated(self, user):
        client = Client()
        response = client.post(LOGIN, {'email': user.email, 'password': self.password})
        self.assertRedirects(response, '/', fetch_redirect_response=False)
        self.assertEqual(client.session[SESSION_KEY], str(user.pk))
        return client

    def event_url(self, event_id):
        return f'/fixture/gestao/{event_id}/'

    def test_TEST_A07_anonymous_get_redirects_and_protected_post_is_forbidden(self):
        path = self.event_url(self.event_a.pk)
        self.assertRedirects(
            self.client.get(path + '?tab=edit'),
            f'{LOGIN}?next={path}%3Ftab%3Dedit',
            fetch_redirect_response=False,
        )
        denied = self.client.post(path, {'name': 'Alteração anônima'})
        self.assertEqual(denied.status_code, 403)
        self.event_a.refresh_from_db()
        self.assertEqual(self.event_a.name, 'Evento privado de A')

    def test_TEST_A07_participant_cannot_access_management_of_either_owner(self):
        participant = self.authenticated(self.participant_a)
        for event in (self.event_a, self.event_b):
            with self.subTest(event=event.pk):
                path = self.event_url(event.pk)
                self.assertEqual(participant.get(path).status_code, 403)
                self.assertEqual(
                    participant.post(path, {'name': 'Alteração de participante'}).status_code, 403
                )
                event.refresh_from_db()
        self.assertEqual(self.event_a.name, 'Evento privado de A')
        self.assertEqual(self.event_b.name, 'Evento privado de B')

    def test_TEST_A07_foreign_and_missing_events_are_indistinguishable(self):
        a = self.authenticated(self.organizer_a)
        b = self.authenticated(self.organizer_b)
        path = self.event_url(self.event_a.pk)
        missing_path = self.event_url(uuid4())

        self.assertContains(a.get(path), 'Evento privado de A')
        self.assertContains(b.get(self.event_url(self.event_b.pk)), 'Evento privado de B')
        foreign_get = b.get(path)
        missing_get = b.get(missing_path)
        self.assertEqual(foreign_get.status_code, 404)
        self.assertEqual(missing_get.status_code, 404)
        self.assertEqual(foreign_get.content, missing_get.content)
        self.assertNotContains(foreign_get, 'Evento privado de A', status_code=404)

        forged = {'owner_id': str(self.organizer_a.pk), 'name': 'Alteração forjada'}
        foreign_post = b.post(path, forged)
        missing_post = b.post(missing_path, forged)
        self.assertEqual(foreign_post.status_code, 404)
        self.assertEqual(missing_post.status_code, 404)
        self.assertEqual(foreign_post.content, missing_post.content)
        self.event_a.refresh_from_db()
        self.assertEqual(self.event_a.name, 'Evento privado de A')
        self.assertEqual(self.event_a.owner_id, self.organizer_a.pk)

    def test_TEST_A08_participant_is_derived_from_session_for_get_and_post(self):
        for user, other in (
            (self.participant_a, self.participant_b),
            (self.participant_b, self.participant_a),
        ):
            with self.subTest(user=user.pk):
                client = self.authenticated(user)
                forged = {
                    'participant_id': str(other.pk),
                    'email': other.email,
                    'role': 'organizer',
                }
                expected = {'id': str(user.pk), 'role': 'participant', 'email': user.email}
                response = client.get(PARTICIPANT, forged)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), expected)
                response = client.post(PARTICIPANT, forged)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), expected)

    def test_TEST_A08_partner_key_does_not_create_web_session(self):
        headers = {'X-Api-Key': settings.CAT_PARTNER_KEY}
        self.assertRedirects(
            self.client.get(PARTICIPANT, headers=headers),
            f'{LOGIN}?next={PARTICIPANT}',
            fetch_redirect_response=False,
        )
        self.assertEqual(self.client.post(PARTICIPANT, headers=headers).status_code, 403)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, self.client.cookies)
