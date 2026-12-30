from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from dwitter import notification_email
from dwitter.models import Comment, Dweet, NotificationSettings

TOP = 20
# A stop for one run, in case something goes very wrong. Who is left out gets
# theirs on the next run
MAX_EMAILS = 500
TITLE_LENGTH = 100
# How far back each newsletter looks, and how long after the last one the next
# is due: a little less, so that running a few minutes early does not cost a day
PERIODS = {
    NotificationSettings.DAILY: (timedelta(days=1), timedelta(hours=20)),
    NotificationSettings.WEEKLY: (timedelta(days=7), timedelta(days=6, hours=12)),
    NotificationSettings.MONTHLY: (timedelta(days=30), timedelta(days=29, hours=12)),
}


def top_dweets(since):
    """ The most awesomed dweets posted since then, with their titles """
    dweets = list(Dweet.objects.filter(posted__gt=since).select_related('author').order_by(
        '-awesome_count', '-id')[:TOP])
    titles = {}
    comments = Comment.objects.filter(reply_to__in=dweets).order_by('-posted', '-id')
    for comment in comments.values('reply_to_id', 'author_id', 'text'):
        # The last one written here is the first comment of the dweet
        titles[comment['reply_to_id']] = comment
    for dweet in dweets:
        first = titles.get(dweet.id)
        text = ' '.join(first['text'].split()) if (
            first and first['author_id'] == dweet.author_id) else ''
        dweet.title = text[:TITLE_LENGTH] + ('...' if len(text) > TITLE_LENGTH else '')
    return dweets


class Command(BaseCommand):
    help = """Email the newsletter with the top new dweets to the users who asked
    for one, daily, weekly or monthly. Meant to run once a day: everybody gets
    theirs when it is due. Nothing is sent for a period without new dweets."""

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true',
                            help='Say who would get an email, and send nothing.')

    def handle(self, *args, **options):
        sent = 0
        now = timezone.now()
        for how_often, (period, due_after) in PERIODS.items():
            subscribers = NotificationSettings.objects.filter(
                newsletter=how_often, user__is_active=True).select_related('user')
            dweets = None
            for settings_of_user in subscribers:
                if (settings_of_user.newsletter_sent
                        and settings_of_user.newsletter_sent > now - due_after):
                    continue
                if not settings_of_user.can_email():
                    continue
                if sent >= MAX_EMAILS:
                    self.stdout.write('Stopped at %d emails' % sent)
                    return
                if dweets is None:
                    dweets = top_dweets(now - period)
                if not dweets:
                    break
                if options['dry_run']:
                    self.stdout.write('Would email u/%s (%s)' % (
                        settings_of_user.user.username, how_often))
                    continue
                try:
                    notification_email.newsletter(
                        settings_of_user.user, how_often, dweets).send()
                except Exception as error:
                    # They get it on the next run
                    self.stderr.write('Could not email u/%s: %s' % (
                        settings_of_user.user.username, error))
                    continue
                settings_of_user.newsletter_sent = now
                settings_of_user.save(update_fields=['newsletter_sent'])
                sent += 1
        self.stdout.write('Sent %d emails' % sent)
