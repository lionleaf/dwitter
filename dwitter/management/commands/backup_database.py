import os
import subprocess
import tempfile
from datetime import date

import boto3
from django.conf import settings
from django.core.mail import mail_admins
from django.core.management.base import BaseCommand, CommandError

from dwitter.webhooks import Webhooks

# Logins, not content: they are not worth storing and are a third of the database
SKIP_DATA_OF = ('django_session',)


class Command(BaseCommand):
    help = """Dump the database and store it in the S3 bucket BACKUP_S3_BUCKET.

    Meant to run once a week. Every dump goes to weekly/. The first one of a
    month also goes to monthly/. How long each is kept is decided by the
    lifecycle rules of the bucket, so the key used here only needs to be
    allowed to upload. A failure is reported to the mod chat and to ADMINS."""

    def add_arguments(self, parser):
        parser.add_argument('--local-only', metavar='DIRECTORY',
                            help='Write the dump to this directory and upload nothing.')

    def handle(self, *args, **options):
        try:
            self.backup(options['local_only'])
        except Exception as error:
            self.report('Database backup FAILED: %s' % error, failure=True)
            raise CommandError(str(error))

    def backup(self, local_directory):
        today = date.today()
        name = 'dwitter-%s.dump' % today.isoformat()

        if local_directory:
            path = os.path.join(local_directory, name)
            self.dump(path)
            self.stdout.write('Wrote %s (%s)' % (path, megabytes(path)))
            return

        bucket = getattr(settings, 'BACKUP_S3_BUCKET', None)
        if not bucket:
            raise Exception('BACKUP_S3_BUCKET is not set')
        s3 = boto3.client(
            's3',
            aws_access_key_id=settings.BACKUP_S3_ACCESS_KEY_ID,
            aws_secret_access_key=settings.BACKUP_S3_SECRET_ACCESS_KEY,
            region_name=getattr(settings, 'BACKUP_S3_REGION', None),
        )

        keys = ['weekly/' + name]
        # A weekly run falls in the first seven days of a month exactly once
        if today.day <= 7:
            keys.append('monthly/dwitter-%s.dump' % today.strftime('%Y-%m'))

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, name)
            self.dump(path)
            size = megabytes(path)
            for key in keys:
                s3.upload_file(path, bucket, key)
                self.stdout.write('Stored %s (%s)' % (key, size))

        if len(keys) > 1:
            # Once a month, so that a long silence in the mod chat means something
            self.report('Database backup stored: %s (%s)' % (keys[-1], size))

    def dump(self, path):
        database = settings.DATABASES['default']
        environment = dict(os.environ, PGPASSWORD=database.get('PASSWORD') or '')
        sslmode = (database.get('OPTIONS') or {}).get('sslmode')
        if sslmode:
            environment['PGSSLMODE'] = sslmode
        # The tools have to be at least as new as the database server
        tools = getattr(settings, 'BACKUP_PG_BIN', '')

        command = [os.path.join(tools, 'pg_dump'), '--format=custom', '--file', path,
                   '--dbname', database['NAME']]
        for option, key in (('--host', 'HOST'), ('--port', 'PORT'), ('--username', 'USER')):
            if database.get(key):
                command += [option, str(database[key])]
        for table in SKIP_DATA_OF:
            command += ['--exclude-table-data', table]
        run(command, environment)

        # A dump that cannot be listed cannot be restored
        run([os.path.join(tools, 'pg_restore'), '--list', path], environment)

    def report(self, message, failure=False):
        self.stdout.write(message)
        if failure:
            message = ('%s %s' % (getattr(settings, 'THEME_ALERT_DISCORD_MENTION', ''),
                                  message)).strip()
            mail_admins('Dwitter database backup failed', message, fail_silently=True)
        Webhooks.send_mod_chat_message(message)


def run(command, environment):
    result = subprocess.run(command, env=environment, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, timeout=1800)
    if result.returncode != 0:
        raise Exception('%s failed: %s' % (
            os.path.basename(command[0]), result.stderr.decode(errors='replace')[-500:]))


def megabytes(path):
    return '%.1f MB' % (os.path.getsize(path) / 1e6)
