from django.core.management.base import BaseCommand

from dwitter import webpush


class Command(BaseCommand):
    help = """Print a new key pair for browser push notifications, as two lines for
    local.py. Make it once: with a different pair, the browsers that subscribed
    with the old one no longer get anything."""

    def handle(self, *args, **options):
        private, public = webpush.new_keys()
        self.stdout.write("WEBPUSH_VAPID_PRIVATE_KEY = '%s'" % private)
        self.stdout.write("WEBPUSH_VAPID_PUBLIC_KEY = '%s'" % public)
