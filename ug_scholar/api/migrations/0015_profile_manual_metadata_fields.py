from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0014_automatic_sync_schedule")]

    operations = [
        migrations.AddField(
            model_name="profile",
            name="manual_metadata_fields",
            field=models.JSONField(blank=True, default=list, editable=False),
        ),
    ]
