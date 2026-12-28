from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from dwitter.models import Comment, Dweet


class Api2HashtagsTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create(username='user')

    def dweet(self, comment):
        dweet = Dweet.objects.create(code='', posted=timezone.now(), author=self.user)
        Comment.objects.create(
            text=comment, posted=timezone.now(), author=self.user, reply_to=dweet)
        return dweet

    def test_most_used_matching_hashtags_first(self):
        self.dweet('#spiral')
        self.dweet('#Sphere #spiral #tree')
        self.dweet('#spiral #sphere')
        self.dweet('#spooky').delete()

        response = self.client.get('/apiv2beta/hashtags/?prefix=SP')
        self.assertEqual(response.json(), [
            {'name': 'spiral', 'dweet_count': 3},
            {'name': 'sphere', 'dweet_count': 2},
        ])
