from datetime import date, timedelta

from django.core.cache import caches
from django.test import TestCase
from django.utils import timezone

from dwitter.models import Theme


class ThemesAPITestCase(TestCase):
    def setUp(self):
        for cache in caches.all():
            cache.clear()

    def test_coming_themes_are_not_shown(self):
        this_month = timezone.now().date().replace(day=1)
        next_month = (this_month + timedelta(days=32)).replace(day=1)
        Theme.objects.create(month=date(2020, 1, 15), title='Old', hashtag='old')
        Theme.objects.create(month=this_month, title='Now', hashtag='Now')
        Theme.objects.create(month=next_month, title='Secret', hashtag='secret')

        response = self.client.get('/apiv2beta/themes/')

        self.assertEqual(response.data['current']['hashtag'], 'now')
        self.assertEqual([theme['title'] for theme in response.data['past']], ['Old'])
        self.assertNotIn('Secret', response.content.decode())
