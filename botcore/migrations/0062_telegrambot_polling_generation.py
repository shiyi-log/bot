from django.db import migrations, models


class Migration(migrations.Migration):
    # 空值表示尚无停机记录，已有机器人和启停意图无需回填。
    bot_online = True
    dependencies = [("botcore", "0061_sentinel_retry_pending")]

    operations = [
        migrations.AddField(
            model_name="telegrambot",
            name="polling_generation",
            field=models.UUIDField(null=True, editable=False),
        ),
    ]
