from django.core.mail import EmailMessage
from django.core.management.base import BaseCommand

from dwitter.models import Notification, NotificationSettings

# The notifications spelled out in one email; the rest are counted
MAX_LISTED = 20
# A stop for the day, in case something goes very wrong
MAX_EMAILS = 500
TEXT_LENGTH = 140


class Command(BaseCommand):
    help = """Email the users who asked for it their unread notifications since the
    last such email. Meant to run once a day. Nobody gets an email without new
    unread notifications, and no notification is mailed twice."""

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true',
                            help='Say who would get an email, and send nothing.')

    def handle(self, *args, **options):
        sent = 0
        subscribers = NotificationSettings.objects.filter(
            email_digest=True, user__is_active=True).exclude(user__email='').select_related('user')
        for settings_of_user in subscribers:
            if sent >= MAX_EMAILS:
                self.stdout.write('Stopped at %d emails' % sent)
                break
            unread = Notification.objects.filter(
                recipient=settings_of_user.user, read=False,
                id__gt=settings_of_user.digested_up_to)
            # Newest first
            notifications = list(unread.select_related('actor', 'comment')[:MAX_LISTED])
            if not notifications:
                continue
            if options['dry_run']:
                self.stdout.write('Would email u/%s' % settings_of_user.user.username)
                continue
            try:
                self.email(settings_of_user.user, notifications, unread.count())
            except Exception as error:
                # They get it tomorrow, with whatever is new by then
                self.stderr.write('Could not email u/%s: %s' % (
                    settings_of_user.user.username, error))
                continue
            settings_of_user.digested_up_to = notifications[0].id
            settings_of_user.save(update_fields=['digested_up_to'])
            sent += 1
        self.stdout.write('Sent %d emails' % sent)

    def email(self, user, notifications, count):
        lines = ['Hi u/%s,' % user.username, '', 'New on Dwitter since the last email:', '']
        for notification in notifications:
            line = '- ' + notification.sentence()
            if notification.comment:
                text = ' '.join(notification.comment.text.split())
                if len(text) > TEXT_LENGTH:
                    text = text[:TEXT_LENGTH] + '...'
                line += ': "%s"' % text
            lines += [line, '  ' + notification.url(), '']
        if count > MAX_LISTED:
            lines += ['...and %d more.' % (count - MAX_LISTED), '']
        unsubscribe = NotificationSettings.unsubscribe_url(user)
        lines += [
            'See them all behind the bell on https://www.dwitter.net/',
            '',
            '--',
            'You get this email because you switched on the daily email in your',
            'Dwitter settings: https://www.dwitter.net/u/%s/settings' % user.username,
            'Stop these emails: ' + unsubscribe,
        ]
        EmailMessage(
            subject='%d new notification%s on Dwitter' % (count, '' if count == 1 else 's'),
            body='\n'.join(lines),
            to=[user.email],
            headers={
                'List-Unsubscribe': '<%s>' % unsubscribe,
                'List-Unsubscribe-Post': 'List-Unsubscribe=One-Click',
            },
        ).send()
