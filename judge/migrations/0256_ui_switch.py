from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('judge', '0255_proctor_protect_statement'),
    ]

    operations = [
        migrations.CreateModel(
            name='UISwitch',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('version', models.CharField(choices=[('classic', 'Classic UI'), ('modern', 'Modern UI')], max_length=10, verbose_name='switched to')),
                ('time', models.DateTimeField(auto_now_add=True, verbose_name='time')),
                ('page', models.CharField(help_text='Path only, without the query.', max_length=255, verbose_name='page')),
                ('asked', models.BooleanField(default=False, verbose_name='asked for a reason')),
                ('reason', models.CharField(blank=True, choices=[('habit', 'I am just used to the old one'), ('find', 'Hard to find things'), ('read', 'Hard to read'), ('bug', 'Something is broken')], max_length=10, verbose_name='reason')),
                ('note', models.CharField(blank=True, max_length=255, verbose_name='note')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='ui_switches', to='judge.profile', verbose_name='user')),
            ],
            options={
                'verbose_name': 'interface switch',
                'verbose_name_plural': 'interface switches',
            },
        ),
    ]
