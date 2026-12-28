from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from dwitter.models import Notification

READ_DAYS = 90
UNREAD_DAYS = 365


class Command(BaseCommand):
    help = """Delete old notifications: read ones after %d days, and any after %d days.
    Meant to run every night.""" % (READ_DAYS, UNREAD_DAYS)

    def handle(self, *args, **options):
        now = timezone.now()
        read, _ = Notification.objects.filter(
            read=True, created__lt=now - timedelta(days=READ_DAYS)).delete()
        unread, _ = Notification.objects.filter(
            created__lt=now - timedelta(days=UNREAD_DAYS)).delete()
        self.stdout.write('Deleted %d read and %d old unread notifications' % (read, unread))
