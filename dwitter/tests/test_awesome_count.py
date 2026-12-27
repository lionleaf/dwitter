from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from dwitter.models import Dweet, hotness_of


class AwesomeCountTestCase(TestCase):
    def setUp(self):
        self.author = User.objects.create(username='author')
        self.fan = User.objects.create(username='fan')
        self.dweet = Dweet.objects.create(code='c', posted=timezone.now(), author=self.author)

    def stored(self):
        dweet = Dweet.with_deleted.get(pk=self.dweet.pk)
        return dweet.awesome_count, dweet.hotness

    def test_stored_count_and_hotness_follow_the_likes(self):
        self.assertEqual(self.stored()[0], 0)

        self.dweet.likes.add(self.author, self.fan)
        self.assertEqual(self.stored(), (2, hotness_of(2, self.dweet.posted)))

        # Removing a like that is not there must not count as one
        self.dweet.likes.remove(self.fan)
        self.dweet.likes.remove(self.fan)
        self.assertEqual(self.stored(), (1, hotness_of(1, self.dweet.posted)))

    def test_recount_repairs_what_a_deleted_user_leaves_behind(self):
        self.dweet.likes.add(self.author, self.fan)
        # The likes of a deleted user go without the dweet being told
        self.fan.delete()
        self.assertEqual(self.stored()[0], 2)

        output = StringIO()
        call_command('recount_awesomes', stdout=output)

        self.assertEqual(self.stored(), (1, hotness_of(1, self.dweet.posted)))
        self.assertIn('1 with a wrong awesome count', output.getvalue())
