from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("api", "0012_syncrun_next_attempt_at"),
    ]

    operations = [
        migrations.AddField(
            model_name="syncrun",
            name="failed_profile_ids",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="syncrun",
            name="retry_of",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="retry_runs",
                to="api.syncrun",
            ),
        ),
    ]
