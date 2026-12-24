from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('judge', '0253_judge_roles'),
    ]

    operations = [
        migrations.AddField(
            model_name='contest',
            name='full_time_limit',
            field=models.BooleanField(default=False, help_text='Users can no longer join once the remaining time is shorter than the time limit, so everyone who joins gets the full time.', verbose_name='full time for late entrants'),
        ),
    ]
