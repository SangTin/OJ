# Removed the Judge0 language machinery; custom runs are judged by the DMOJ judge.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('judge', '0249_profile_must_change_password'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='language',
            name='judge0',
        ),
        migrations.DeleteModel(
            name='Judge0Language',
        ),
    ]
