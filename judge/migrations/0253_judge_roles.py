from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('judge', '0252_proctor_room_and_finish'),
    ]

    operations = [
        migrations.AddField(
            model_name='judge',
            name='grades_submissions',
            field=models.BooleanField(default=True, help_text='Whether this judge grades submissions. It needs the test data of the problems.', verbose_name='grade submissions'),
        ),
        migrations.AddField(
            model_name='judge',
            name='runs_code',
            field=models.BooleanField(default=True, help_text='Whether this judge handles the Run button. Judges that only run code are used first.', verbose_name='run code'),
        ),
    ]
