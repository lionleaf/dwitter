from django.core.management.base import BaseCommand
from django.db.models import Count, IntegerField, OuterRef, Subquery
from django.db.models.functions import Coalesce

from dwitter.models import Dweet, hotness_of


class Command(BaseCommand):
    help = """Find dweets whose stored awesome count or hotness no longer matches their
    likes, and set them right. They are kept up to date as likes are added and removed,
    but not when likes disappear another way: a deleted user, or a change made directly
    in the database. Meant to run every night; prints what it found."""

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true',
                            help='Only report, change nothing')

    def handle(self, *args, **options):
        likes = Dweet.likes.through.objects.filter(dweet_id=OuterRef('pk')).order_by()
        likes = likes.values('dweet_id').annotate(n=Count('*')).values('n')
        rows = Dweet.with_deleted.annotate(
            likes_now=Coalesce(Subquery(likes, output_field=IntegerField()), 0)
        ).values_list('id', 'posted', 'awesome_count', 'hotness', 'likes_now')

        wrong_count, wrong_hotness = [], []
        for dweet_id, posted, stored_count, stored_hotness, likes_now in rows.iterator():
            if stored_count != likes_now:
                wrong_count.append(dweet_id)
            elif abs(stored_hotness - hotness_of(likes_now, posted)) > 1e-6:
                wrong_hotness.append(dweet_id)

        self.stdout.write('%d dweets checked: %d with a wrong awesome count, '
                          '%d more with a wrong hotness' % (
                              len(rows), len(wrong_count), len(wrong_hotness)))
        if options['dry_run']:
            return

        # One at a time and under the same lock as a like, so that a like that
        # arrives while this runs is not lost
        for dweet in Dweet.with_deleted.filter(id__in=wrong_count + wrong_hotness):
            dweet.update_like_totals()
        if wrong_count or wrong_hotness:
            self.stdout.write('Corrected %d dweets' % (len(wrong_count) + len(wrong_hotness)))
