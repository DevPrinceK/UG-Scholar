from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0015_profile_manual_metadata_fields")]

    operations = [
        # Do not rewrite legacy 1900 dates: both real and missing years used
        # the same value, and the original year wasn't kept separately.
        migrations.AlterField(
            model_name="publication",
            name="year",
            field=models.IntegerField(blank=True, db_index=True, null=True),
        ),
        migrations.AlterModelOptions(
            name="publication",
            options={
                "ordering": [models.F("year").desc(nulls_last=True)],
                "verbose_name_plural": "publications",
            },
        ),
    ]
