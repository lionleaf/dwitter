from django.contrib.auth.models import User
from django.core.cache import caches
from django.test import TestCase, override_settings

from dwitter.views_v2 import LoginBurstThrottle

# How many attempts are allowed in a minute
BURST = LoginBurstThrottle().num_requests


@override_settings(THROTTLE_ENABLED=True)
class Api2LoginThrottleTestCase(TestCase):
    def setUp(self):
        for each in caches.all():
            each.clear()
        User.objects.create_user(username='user1', password='user1Pass')

    def tearDown(self):
        for each in caches.all():
            each.clear()

    def login(self, password, **headers):
        return self.client.post('/apiv2beta/api-token-auth/',
                                {'username': 'user1', 'password': password}, **headers)

    def test_attempt_over_the_limit_is_refused(self):
        for _ in range(BURST):
            self.assertEqual(self.login('wrong').status_code, 400)

        response = self.login('wrong')
        self.assertEqual(response.status_code, 429)
        self.assertIn('Retry-After', response)
        self.assertIn('detail', response.json())

    def test_client_cannot_dodge_the_limit_with_a_forged_header(self):
        # nginx appends the real address; anything before it comes from the client
        for i in range(BURST):
            self.login('wrong', HTTP_X_FORWARDED_FOR='10.0.0.%d, 203.0.113.1' % i)

        response = self.login('wrong', HTTP_X_FORWARDED_FOR='10.9.9.9, 203.0.113.1')
        self.assertEqual(response.status_code, 429)
