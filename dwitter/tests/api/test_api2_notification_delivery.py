from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from dwitter import webpush
from dwitter.models import Comment, Dweet, NotificationSettings, PushSubscription


class NotificationDeliveryTestCase(TestCase):
    def setUp(self):
        self.author = User.objects.create(username='author', email='author@example.com')
        self.fan = User.objects.create(username='fan', email='fan@example.com')
        self.dweet = Dweet.objects.create(code='c', posted=timezone.now(), author=self.author)
        self.client = APIClient()
        self.client.credentials(
            HTTP_AUTHORIZATION='Token ' + Token.objects.create(user=self.author).key)

    def comment(self, text):
        return Comment.objects.create(
            reply_to=self.dweet, author=self.fan, text=text, posted=timezone.now())

    def test_digest_is_opt_in_and_mails_each_notification_once(self):
        self.comment('before opting in')
        call_command('send_notification_digest')
        self.assertEqual(len(mail.outbox), 0)

        self.client.post('/apiv2beta/notifications/settings/', {'email': 'daily'},
                         format='json')
        # Nothing is mailed until the address is confirmed, by the button behind the link
        self.assertEqual(len(mail.outbox), 1)
        confirm = NotificationSettings.confirm_url(self.author).split('dwitter.net')[1]
        self.comment('before confirming')
        call_command('send_notification_digest')
        APIClient().get(confirm)
        self.assertEqual(len(mail.outbox), 1)
        APIClient().post(confirm)
        mail.outbox.clear()

        self.comment('after opting in')
        call_command('send_notification_digest')
        call_command('send_notification_digest')
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['author@example.com'])
        self.assertIn('after opting in', mail.outbox[0].body)
        self.assertNotIn('before opting in', mail.outbox[0].body)
        self.assertNotIn('before confirming', mail.outbox[0].body)

        # The link in the email stops them, without a login and only by a POST
        link = NotificationSettings.unsubscribe_url(self.author).split('dwitter.net')[1]
        self.assertIn(link, mail.outbox[0].body)
        APIClient().get(link)
        self.assertEqual(NotificationSettings.objects.get(user=self.author).email, 'daily')
        APIClient().post(link)
        self.assertEqual(NotificationSettings.objects.get(user=self.author).email, 'none')
        self.assertEqual(APIClient().post(link + 'x').status_code, 400)

    def test_newsletter_is_opt_in_and_comes_once_a_period(self):
        call_command('send_newsletter')
        self.assertEqual(len(mail.outbox), 0)

        self.client.post('/apiv2beta/notifications/settings/', {'newsletter': 'weekly'},
                         format='json')
        mail.outbox.clear()   # the email that asks to confirm the address
        call_command('send_newsletter')
        self.assertEqual(len(mail.outbox), 0)
        NotificationSettings.objects.update(confirmed_email='author@example.com')

        call_command('send_newsletter')
        call_command('send_newsletter')
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('/d/%d' % self.dweet.id, mail.outbox[0].body)

        # The link in it stops the newsletter, and nothing else
        self.client.post('/apiv2beta/notifications/settings/', {'email': 'daily'},
                         format='json')
        NotificationSettings.objects.update(newsletter_sent=None)
        APIClient().post(
            NotificationSettings.newsletter_unsubscribe_url(self.author).split('dwitter.net')[1])
        call_command('send_newsletter')
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(NotificationSettings.objects.get().email, 'daily')

    def test_push_goes_only_to_push_services(self):
        private, public = webpush.new_keys()
        browser = {'p256dh': public, 'auth': 'AAAAAAAAAAAAAAAAAAAAAA'}
        with override_settings(WEBPUSH_VAPID_PRIVATE_KEY=private, WEBPUSH_VAPID_PUBLIC_KEY=public):
            for endpoint, accepted in (('https://fcm.googleapis.com/fcm/send/abc', True),
                                       ('https://example.com/fcm.googleapis.com', False),
                                       ('http://169.254.169.254/', False)):
                response = self.client.post('/apiv2beta/notifications/push/subscribe/',
                                            {'endpoint': endpoint, 'keys': browser}, format='json')
                self.assertEqual(response.status_code == 200, accepted, endpoint)
            self.assertEqual(PushSubscription.objects.count(), 1)

            with mock.patch('dwitter.webpush.requests.post') as post, \
                    mock.patch('dwitter.models.Thread') as thread:
                post.return_value.status_code = 410
                with self.captureOnCommitCallbacks(execute=True):
                    self.comment('hello')
                thread.call_args.kwargs['target']()
            self.assertEqual(post.call_args.args[0], 'https://fcm.googleapis.com/fcm/send/abc')
            # 410: the browser is gone, and so is the subscription
            self.assertEqual(PushSubscription.objects.count(), 0)
