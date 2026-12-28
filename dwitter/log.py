import threading
import time

from django.conf import settings
from django.utils.log import AdminEmailHandler


class ThrottledAdminEmailHandler(AdminEmailHandler):
    """
    Mails the admins about server errors like Django's own handler, but only a few
    an hour. Without a limit a burst of errors is a burst of emails, and those
    count against the same monthly allowance as the password reset emails.

    The count is kept per process, so the limit for the whole site is
    ERROR_EMAILS_PER_HOUR_PER_WORKER times the number of gunicorn workers.
    """
    HOUR = 60 * 60

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.counter_lock = threading.Lock()
        self.hour_started = None
        self.sent = 0
        self.held_back = 0
        self.note = ''

    def emit(self, record):
        limit = getattr(settings, 'ERROR_EMAILS_PER_HOUR_PER_WORKER', 2)
        now = time.monotonic()
        with self.counter_lock:
            if self.hour_started is None or now - self.hour_started >= self.HOUR:
                self.hour_started = now
                self.sent = 0
            if self.sent >= limit:
                self.held_back += 1
                return
            self.sent += 1
            self.note = ''
            if self.held_back:
                self.note = ('%d earlier errors were not mailed, to stay under the limit.\n\n'
                             % self.held_back)
                self.held_back = 0
            if self.sent == limit:
                self.note += ('This worker now stays quiet for up to an hour: '
                              'further errors are counted, not mailed.\n\n')
            super().emit(record)

    def send_mail(self, subject, message, *args, **kwargs):
        super().send_mail(subject, self.note + message, *args, **kwargs)
