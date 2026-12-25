from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase

DAYS_180 = 60 * 60 * 24 * 180


class SessionExpiryTestCase(TestCase):
    def test_settings_give_sliding_180_day_window(self):
        self.assertEqual(settings.SESSION_COOKIE_AGE, DAYS_180)
        self.assertTrue(settings.SESSION_SAVE_EVERY_REQUEST)
        self.assertFalse(settings.SESSION_EXPIRE_AT_BROWSER_CLOSE)

    def test_logged_in_request_refreshes_session_cookie(self):
        User.objects.create_user(username='user', password='hunter2')
        self.assertTrue(self.client.login(username='user', password='hunter2'))

        response = self.client.get('/about')

        self.assertEqual(response.status_code, 200)
        cookie = response.cookies[settings.SESSION_COOKIE_NAME]
        self.assertEqual(cookie['max-age'], DAYS_180)
