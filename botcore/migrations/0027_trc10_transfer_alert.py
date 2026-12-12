from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("botcore", "0026_telegrambotuser_private_seen")]

    operations = [
        migrations.AlterField(
            model_name="tronalert",
            name="alert_type",
            field=models.CharField(
                choices=[
                    ("resource_changed", "Resource changed"),
                    ("authorization_changed", "Authorization changed"),
                    ("permission_changed", "Permission changed"),
                    ("trc10_transfer", "TRC10 transfer"),
                ],
                db_index=True,
                max_length=32,
            ),
        ),
    ]
