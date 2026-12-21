from django.db import migrations, models


class Migration(migrations.Migration):
    bot_online = True
    dependencies = [("botcore", "0056_bark_personal_preview")]

    operations = [
        migrations.AddField(
            model_name="telegrambroadcast",
            name="private_user_id",
            field=models.BigIntegerField(null=True, editable=False),
        ),
    ]
