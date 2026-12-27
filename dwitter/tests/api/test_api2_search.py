from urllib.parse import quote

from django.contrib.auth.models import User
from django.core.cache import caches
from django.test import TestCase, override_settings
from django.utils import timezone

from dwitter.models import Comment, Dweet
from dwitter.views_v2 import SearchBurstThrottle


class Api2SearchTestCase(TestCase):
    def setUp(self):
        for each in caches.all():
            each.clear()
        self.alice = User.objects.create(username='alice')
        self.bob = User.objects.create(username='Bobby')

        self.rects = self.create_dweet(1, self.alice, 'x.fillRect(0,0,9,9)')
        self.arcs = self.create_dweet(2, self.bob, 'x.arc(9,9,9,0,7);x.fill()')
        self.text = self.create_dweet(3, self.alice, 'x.fillText("hi",9,9)')

        self.comment(self.rects, self.alice, 'Rotating squares')
        self.comment(self.arcs, self.bob, 'A circle')
        self.comment(self.arcs, self.alice, 'Nice circle, very round')

    def tearDown(self):
        for each in caches.all():
            each.clear()

    def create_dweet(self, dweet_id, author, code):
        dweet = Dweet.objects.create(id=dweet_id, code=code, posted=timezone.now(), author=author)
        dweet.likes.add(author)
        return dweet

    def comment(self, dweet, author, text):
        return Comment.objects.create(reply_to=dweet, author=author, text=text,
                                      posted=timezone.now())

    def search(self, text, extra=''):
        response = self.client.get(
            '/apiv2beta/dweets/?order_by=posted&search=' + quote(text) + extra)
        self.assertEqual(response.status_code, 200)
        return [d['id'] for d in response.json()['results']]

    def test_dweet_with_several_matching_comments_is_listed_once(self):
        self.assertEqual(self.search('circle'), [2])

    def test_awesome_count_is_not_changed_by_searching(self):
        self.arcs.likes.add(self.alice)
        response = self.client.get('/apiv2beta/dweets/?search=circle')
        self.assertEqual(response.json()['results'][0]['awesome_count'], 2)

    @override_settings(THROTTLE_ENABLED=True)
    def test_searches_are_limited_but_the_feeds_are_not(self):
        for _ in range(SearchBurstThrottle().num_requests):
            self.assertEqual(self.client.get('/apiv2beta/dweets/?search=circle').status_code, 200)

        self.assertEqual(self.client.get('/apiv2beta/dweets/?search=circle').status_code, 429)
        self.assertEqual(self.client.get('/apiv2beta/dweets/').status_code, 200)
