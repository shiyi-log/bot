from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("botcore", "0035_id_query_buttons"),
    ]

    operations = [
        migrations.AddField(
            model_name="botsettings",
            name="tron_default_energy_threshold",
            field=models.PositiveBigIntegerField(db_default=1, default=1),
        ),
        migrations.AddField(
            model_name="botsettings",
            name="tron_default_bandwidth_threshold",
            field=models.PositiveBigIntegerField(db_default=1, default=1),
        ),
    ]
