from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from dwitter.models import Comment, Dweet


class Api1FilterTestCase(TestCase):
    def setUp(self):
        self.user1 = User.objects.create(username='user1', password='')
        self.user2 = User.objects.create(username='user2', password='')
        self.dweet1 = Dweet.objects.create(
            id=1, code='dweet1 code', posted=timezone.now(), author=self.user1)
        self.dweet2 = Dweet.objects.create(
            id=2, code='dweet2 code', posted=timezone.now(), author=self.user2,
            reply_to=self.dweet1)
        self.dweet3 = Dweet.objects.create(
            id=3, code='dweet3 code', posted=timezone.now(), author=self.user2)
        Comment.objects.create(
            id=1, text='comment1', posted=timezone.now(), reply_to=self.dweet1, author=self.user1)
        Comment.objects.create(
            id=2, text='comment2', posted=timezone.now(), reply_to=self.dweet2, author=self.user2)

    def get_ids(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return sorted(result['id'] for result in response.json()['results'])

    def test_dweets_unfiltered(self):
        self.assertEqual(self.get_ids('/api/dweets/'), [1, 2, 3])

    def test_dweets_filter_by_author(self):
        self.assertEqual(self.get_ids('/api/dweets/?author=user1'), [1])
        self.assertEqual(self.get_ids('/api/dweets/?author=user2'), [2, 3])
        self.assertEqual(self.get_ids('/api/dweets/?author=nobody'), [])

    def test_dweets_filter_by_remix_of(self):
        self.assertEqual(self.get_ids('/api/dweets/?remix_of=1'), [2])
        self.assertEqual(self.get_ids('/api/dweets/?remix_of=3'), [])

    def test_comments_filter_by_reply_to(self):
        self.assertEqual(self.get_ids('/api/comments/?reply_to=1'), [1])
        self.assertEqual(self.get_ids('/api/comments/?reply_to=2'), [2])

    def test_comments_filter_by_author(self):
        self.assertEqual(self.get_ids('/api/comments/?author=%d' % self.user2.id), [2])
