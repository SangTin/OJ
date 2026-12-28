from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('judge', '0254_contest_full_time_limit'),
    ]

    operations = [
        migrations.AddField(
            model_name='contest',
            name='proctor_protect_statement',
            field=models.BooleanField(default=False, help_text='Keep problem statements out of the page source, printouts and most saved pages. Only applies to proctored contests.', verbose_name='protect problem statements'),
        ),
        migrations.AlterField(
            model_name='proctoroverride',
            name='feature',
            field=models.CharField(choices=[('enabled', 'proctored contest'), ('require_code', 'require room code'), ('quiet_notifications', 'quiet notifications'), ('lock_clipboard', 'lock clipboard'), ('block_shortcuts', 'block keyboard shortcuts'), ('fullscreen', 'require full screen'), ('idle_check', 'check for inactivity'), ('extension_check', 'check browser extensions'), ('protect_statement', 'protect problem statements')], max_length=20, verbose_name='feature'),
        ),
    ]
