from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone
from rest_framework.authtoken.models import Token

from dwitter.models import Dweet


class Api2AwesomedByTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.author = User.objects.create(username='author')
        self.fan = User.objects.create(username='fan')
        self.other = User.objects.create(username='other')

        self.liked = self.create_dweet(1, [self.author, self.fan, self.other])
        self.not_liked = self.create_dweet(2, [self.author])

    def tearDown(self):
        cache.clear()

    def create_dweet(self, dweet_id, liked_by):
        dweet = Dweet.objects.create(
            id=dweet_id, code='dweet code', posted=timezone.now(), author=self.author)
        dweet.likes.set(liked_by)
        return dweet

    def get_dweets(self, query):
        response = self.client.get('/apiv2beta/dweets/?' + query)
        self.assertEqual(response.status_code, 200)
        return response.json()['results']

    def test_only_dweets_the_user_awesomed(self):
        dweets = self.get_dweets('awesomed_by=fan')
        self.assertEqual([d['id'] for d in dweets], [1])

    def test_awesome_count_still_counts_everyone(self):
        dweets = self.get_dweets('awesomed_by=fan')
        self.assertEqual(dweets[0]['awesome_count'], 3)

    def test_unknown_user_gives_empty_list(self):
        self.assertEqual(self.get_dweets('awesomed_by=nobody'), [])

    def test_combines_with_other_filters(self):
        self.assertEqual(len(self.get_dweets('awesomed_by=author')), 2)
        self.assertEqual(self.get_dweets('awesomed_by=fan&username=nobody'), [])


class Api2SessionCookieTestCase(TestCase):
    """A browser that still has a session cookie from the Django frontend."""

    def setUp(self):
        self.user = User.objects.create_user(username='user1', password='user1Pass')
        # Like a browser: no CSRF token is sent with API requests
        self.client = Client(enforce_csrf_checks=True)

    def test_session_token_returns_the_users_token(self):
        self.client.force_login(self.user)
        response = self.client.get('/apiv2beta/session-token/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['token'], Token.objects.get(user=self.user).key)
        self.assertEqual(response['Cache-Control'], 'no-store')

    def test_session_token_reuses_an_existing_token(self):
        token = Token.objects.create(user=self.user)
        self.client.force_login(self.user)
        response = self.client.get('/apiv2beta/session-token/')
        self.assertEqual(response.json()['token'], token.key)

    def test_session_token_refuses_anonymous(self):
        response = self.client.get('/apiv2beta/session-token/')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Token.objects.count(), 0)

    def test_session_token_ignores_token_authentication(self):
        token = Token.objects.create(user=self.user)
        response = self.client.get('/apiv2beta/session-token/',
                                   HTTP_AUTHORIZATION='token ' + token.key)
        self.assertEqual(response.status_code, 403)

    def test_session_token_is_get_only(self):
        self.client.force_login(self.user)
        response = self.client.post('/apiv2beta/session-token/')
        self.assertIn(response.status_code, (403, 405))

    def test_login_works_with_a_session_cookie(self):
        self.client.force_login(self.user)
        response = self.client.post('/apiv2beta/api-token-auth/',
                                    {'username': 'user1', 'password': 'user1Pass'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('token', response.json())

    def test_login_still_checks_the_password(self):
        self.client.force_login(self.user)
        response = self.client.post('/apiv2beta/api-token-auth/',
                                    {'username': 'user1', 'password': 'wrong'})
        self.assertEqual(response.status_code, 400)
