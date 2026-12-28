from django.conf import settings
from django.core.mail import mail_admins
from django.core.management.base import BaseCommand
from django.utils import timezone

from dwitter.models import Theme
from dwitter.webhooks import Webhooks

# Warn when fewer than this many months have a theme waiting
LOW_STOCK = 3


class Command(BaseCommand):
    help = """Announce this month's theme on Discord if that has not been done yet, and
    warn the admins when the list of coming themes is running out. Meant to run every
    day: it does nothing on a day without news."""

    def handle(self, *args, **options):
        theme = Theme.objects.filter(month=Theme.this_month()).first()
        today = timezone.now().date()

        if theme is None:
            # Out of themes. Say so once a month, not every day.
            if today.day == 1:
                self.warn_if_low(None)
            return

        if theme.announced:
            return

        webhook = Webhooks.theme_webhook()
        sent = Webhooks.send_discord_message(self.announcement(theme), webhook)
        if not sent and webhook:
            # Discord did not take it: leave the theme unannounced and try again tomorrow
            self.stderr.write('Could not announce "%s" on Discord' % theme.title)
            return

        theme.announced = timezone.now()
        theme.save(update_fields=['announced'])
        self.stdout.write('Announced "%s"' % theme.title)
        self.warn_if_low(theme)

    def announcement(self, theme):
        lines = ['**Theme of the month: %s**' % theme.title]
        if theme.description:
            lines.append(theme.description)
        lines.append('Add #%s to your dweet to take part: https://www.dwitter.net/h/%s' % (
            theme.hashtag, theme.hashtag))
        return '\n'.join(lines)

    def warn_if_low(self, theme):
        left = Theme.upcoming().count()
        if left >= LOW_STOCK:
            return

        if theme is None:
            subject = 'Dwitter has no theme this month'
        else:
            subject = 'Dwitter themes are running out: %d left after this month' % left
        last = Theme.objects.order_by('-month').first()
        message = '%s. %s Add more at https://www.dwitter.net/admin/dwitter/theme/' % (
            subject,
            'The last one is for %s.' % last.month.strftime('%B %Y') if last else 'There are none.')

        mail_admins(subject, message, fail_silently=True)
        mention = getattr(settings, 'THEME_ALERT_DISCORD_MENTION', '')
        Webhooks.send_mod_chat_message((mention + ' ' + message).strip())
        self.stdout.write(subject)
