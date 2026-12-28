from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from dwitter import notification_email
from dwitter.models import Notification, NotificationSettings

# A stop for the day, in case something goes very wrong
MAX_EMAILS = 500
# A little under a week, so that running a few minutes early does not cost a day
WEEK = timedelta(days=6, hours=12)


class Command(BaseCommand):
    help = """Email the users who asked for a daily or a weekly email their unread
    notifications since the last such email. Meant to run once a day. Nobody gets
    an email without new unread notifications, and no notification is mailed twice."""

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true',
                            help='Say who would get an email, and send nothing.')

    def handle(self, *args, **options):
        sent = 0
        now = timezone.now()
        subscribers = NotificationSettings.objects.filter(
            email__in=(NotificationSettings.DAILY, NotificationSettings.WEEKLY),
            user__is_active=True).select_related('user')
        for settings_of_user in subscribers:
            if not settings_of_user.can_email():
                continue
            if sent >= MAX_EMAILS:
                self.stdout.write('Stopped at %d emails' % sent)
                break
            if (settings_of_user.email == NotificationSettings.WEEKLY
                    and settings_of_user.last_emailed > now - WEEK):
                continue
            unread = Notification.objects.filter(
                recipient=settings_of_user.user, read=False,
                id__gt=settings_of_user.emailed_up_to)
            # Newest first
            notifications = list(unread.select_related('actor', 'comment')[
                :notification_email.MAX_LISTED])
            if not notifications:
                continue
            if options['dry_run']:
                self.stdout.write('Would email u/%s' % settings_of_user.user.username)
                continue
            try:
                notification_email.message(
                    settings_of_user.user, notifications, unread.count()).send()
            except Exception as error:
                # They get it tomorrow, with whatever is new by then
                self.stderr.write('Could not email u/%s: %s' % (
                    settings_of_user.user.username, error))
                continue
            settings_of_user.emailed_up_to = notifications[0].id
            settings_of_user.last_emailed = now
            settings_of_user.save(update_fields=['emailed_up_to', 'last_emailed'])
            sent += 1
        self.stdout.write('Sent %d emails' % sent)
