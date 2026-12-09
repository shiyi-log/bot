from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("botcore", "0014_telegram_update_receipt")]

    operations = [
        migrations.AddField(
            model_name="telegrambot",
            name="telegram_name",
            field=models.CharField(blank=True, editable=False, max_length=128, null=True),
        ),
    ]
