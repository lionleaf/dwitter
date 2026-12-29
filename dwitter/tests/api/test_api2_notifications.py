from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from dwitter.models import Comment, Dweet, Notification


class NotificationsTestCase(TestCase):
    def setUp(self):
        self.author = User.objects.create(username='author')
        self.fan = User.objects.create(username='fan')
        self.friend = User.objects.create(username='friend')
        self.dweet = Dweet.objects.create(code='c', posted=timezone.now(), author=self.author)

    def comment(self, user, text):
        return Comment.objects.create(
            reply_to=self.dweet, author=user, text=text, posted=timezone.now())

    def kinds_for(self, user):
        return sorted(Notification.objects.filter(recipient=user).values_list('kind', flat=True))

    def client_for(self, user):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION='Token ' + Token.objects.create(user=user).key)
        return client

    def test_who_is_notified(self):
        # A title by the author themselves tells nobody
        self.comment(self.author, 'my own title')
        self.assertEqual(Notification.objects.count(), 0)

        # The author hears of a comment once, also when it mentions them;
        # a mentioned user hears of the mention; the commenter hears nothing
        self.comment(self.fan, 'nice one u/author, look at this u/friend. And u/fan and u/nobody')
        self.assertEqual(self.kinds_for(self.author), ['comment'])
        self.assertEqual(self.kinds_for(self.friend), ['mention'])
        self.assertEqual(self.kinds_for(self.fan), [])

        remix = Dweet.objects.create(code='r', posted=timezone.now(), author=self.fan,
                                     reply_to=self.dweet)
        self.assertEqual(self.kinds_for(self.author), ['comment', 'remix'])

        # Having commented, the fan follows the dweet and hears of what others do
        # there, until they unfollow it. A mention still reaches them after that
        self.comment(self.friend, 'me too')
        self.assertEqual(self.kinds_for(self.fan), ['followed_comment'])
        self.client_for(self.fan).post('/apiv2beta/notifications/unfollow/',
                                       {'dweet_id': self.dweet.id}, format='json')
        self.comment(self.friend, 'and again')
        self.comment(self.fan, 'I am not back by commenting')
        self.comment(self.friend, 'hello u/fan')
        self.assertEqual(self.kinds_for(self.fan), ['followed_comment', 'mention'])
        # The friend commented too, so follows the dweet and hears of a remix of it
        second_remix = Dweet.objects.create(code='r2', posted=timezone.now(), author=self.fan,
                                            reply_to=self.dweet)
        self.assertIn('followed_remix', self.kinds_for(self.friend))
        second_remix.delete()
        Notification.objects.filter(actor=self.friend).delete()
        Comment.objects.filter(author=self.friend).delete()

        # Deleted content takes its notifications with it
        remix.delete()
        Comment.objects.filter(author=self.fan).delete()
        self.assertEqual(Notification.objects.count(), 0)

    def test_awesomes_are_counted_in_one_notification(self):
        def counts():
            return list(Notification.objects.filter(
                recipient=self.author, kind='awesome').values_list('awesomes', 'read'))

        self.dweet.likes.add(self.author)
        self.assertEqual(counts(), [])
        self.dweet.likes.add(self.fan)
        self.dweet.likes.add(self.fan)
        self.dweet.likes.add(self.friend)
        self.assertEqual(counts(), [(2, False)])
        self.assertIsNone(Notification.objects.get().actor)

        # One that is taken back is not counted, and nothing is left at zero
        self.dweet.likes.remove(self.friend)
        self.dweet.likes.remove(self.friend)
        self.assertEqual(counts(), [(1, False)])
        self.dweet.likes.remove(self.fan)
        self.assertEqual(counts(), [])

        # After the author has seen the count, a new one starts
        self.dweet.likes.add(self.fan)
        Notification.objects.update(read=True)
        self.dweet.likes.add(self.friend)
        self.assertEqual(counts(), [(1, False), (1, True)])

        # Not for those who turned it off
        self.client_for(self.author).post(
            '/apiv2beta/notifications/settings/', {'awesomes': False}, format='json')
        Notification.objects.all().delete()
        self.dweet.likes.remove(self.fan)
        self.dweet.likes.add(self.fan)
        self.assertEqual(counts(), [])

    def test_api_shows_only_your_own_and_marks_them_read(self):
        self.comment(self.fan, 'first')
        self.comment(self.fan, 'second u/friend')
        author, friend = self.client_for(self.author), self.client_for(self.friend)

        self.assertEqual(APIClient().get('/apiv2beta/notifications/').status_code, 401)
        self.assertEqual(friend.get('/apiv2beta/notifications/unread_count/').data,
                         {'unread_count': 1})

        listing = author.get('/apiv2beta/notifications/').data
        self.assertEqual(listing['unread_count'], 2)
        self.assertEqual([n['text'] for n in listing['results']], ['second u/friend', 'first'])
        self.assertEqual(listing['results'][0]['actor']['username'], 'fan')

        # Marking up to the older one leaves the newer one unread, and nobody else's
        oldest = listing['results'][1]['id']
        self.assertEqual(author.post('/apiv2beta/notifications/mark_read/',
                                     {'up_to': oldest}, format='json').data,
                         {'unread_count': 1})
        friend.post('/apiv2beta/notifications/mark_read/')
        self.assertEqual(author.get('/apiv2beta/notifications/unread_count/').data,
                         {'unread_count': 1})

        # Nobody can delete or clear the notifications of somebody else
        friend.delete('/apiv2beta/notifications/%d/' % oldest)
        friend.post('/apiv2beta/notifications/clear/')
        self.assertEqual(self.kinds_for(self.author), ['comment', 'comment'])
        self.assertEqual(self.kinds_for(self.friend), [])
        author.delete('/apiv2beta/notifications/%d/' % oldest)
        self.assertEqual(self.kinds_for(self.author), ['comment'])
        author.post('/apiv2beta/notifications/clear/')
        self.assertEqual(self.kinds_for(self.author), [])
