from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("botcore", "0031_telegrambotbutton_submenu"),
    ]

    operations = [
        migrations.AddField(
            model_name="telegrambotuser",
            name="keyboard_digest",
            field=models.CharField(max_length=64, blank=True, default="", db_default="", editable=False),
        ),
    ]
