from django.db import migrations, models
from django.db.models import Count, IntegerField, OuterRef, Subquery
from django.db.models.functions import Coalesce


def count_likes(apps, schema_editor):
    Dweet = apps.get_model('dwitter', 'Dweet')
    likes = Dweet.likes.through.objects.filter(
        dweet_id=OuterRef('pk')).order_by().values('dweet_id').annotate(n=Count('*')).values('n')
    Dweet.objects.update(
        awesome_count=Coalesce(Subquery(likes, output_field=IntegerField()), 0))


class Migration(migrations.Migration):

    dependencies = [
        ('dwitter', '0022_alter_dweet_reply_to'),
    ]

    operations = [
        migrations.AddField(
            model_name='dweet',
            name='awesome_count',
            field=models.IntegerField(default=0, db_default=0),
        ),
        migrations.RunPython(count_likes, migrations.RunPython.noop),
        migrations.AddIndex(
            model_name='dweet',
            index=models.Index(fields=['-awesome_count', '-id'], name='dweet_awesome_idx'),
        ),
    ]
