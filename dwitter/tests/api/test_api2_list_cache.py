from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.authtoken.models import Token

from dwitter.models import Dweet


class Api2DweetListCacheTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create(username='user1', password='')
        self.token = Token.objects.create(user=self.user)
        self.create_dweet(1)

    def tearDown(self):
        cache.clear()

    def create_dweet(self, dweet_id):
        dweet = Dweet.objects.create(
            id=dweet_id, code='dweet code', posted=timezone.now(), author=self.user)
        dweet.likes.add(self.user)
        return dweet

    def get_dweets(self, **kwargs):
        response = self.client.get('/apiv2beta/dweets/', **kwargs)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_anonymous_list_is_cached(self):
        self.assertEqual(self.get_dweets()['count'], 1)
        self.create_dweet(2)
        self.assertEqual(self.get_dweets()['count'], 1)
        cache.clear()
        self.assertEqual(self.get_dweets()['count'], 2)

    def test_anonymous_cache_varies_on_query_string(self):
        self.assertEqual(self.get_dweets()['count'], 1)
        self.create_dweet(2)
        response = self.client.get('/apiv2beta/dweets/?order_by=posted')
        self.assertEqual(response.json()['count'], 2)

    def test_authenticated_list_is_not_cached(self):
        auth = {'HTTP_AUTHORIZATION': 'token ' + self.token.key}
        # Fill the cache as an anonymous user first
        self.assertFalse(self.get_dweets()['results'][0]['has_user_awesomed'])
        self.create_dweet(2)

        dweets = self.get_dweets(**auth)
        self.assertEqual(dweets['count'], 2)
        self.assertTrue(dweets['results'][0]['has_user_awesomed'])
        # ...and what a logged in user sees must not end up in the cache
        self.assertEqual(self.get_dweets()['count'], 1)
        self.assertFalse(self.get_dweets()['results'][0]['has_user_awesomed'])

    def test_limit_is_capped(self):
        # Without a cap, one request for every dweet can use up a worker's memory
        for dweet_id in range(2, 103):
            Dweet.objects.create(
                id=dweet_id, code='dweet code', posted=timezone.now(), author=self.user)

        for url in ('/apiv2beta/dweets/?limit=100000', '/api/dweets/?limit=100000'):
            self.assertEqual(len(self.client.get(url).json()['results']), 100)

    def test_unknown_parameter_does_not_get_around_the_cache(self):
        self.assertEqual(self.get_dweets()['count'], 1)
        self.create_dweet(2)
        response = self.client.get('/apiv2beta/dweets/?anything=1')
        self.assertEqual(response.json()['count'], 1)
