from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0011_publication_thematic_classification")]

    operations = [
        migrations.AddField(
            model_name="syncrun",
            name="next_attempt_at",
            field=models.DateTimeField(
                blank=True,
                db_index=True,
                null=True,
            ),
        ),
    ]
