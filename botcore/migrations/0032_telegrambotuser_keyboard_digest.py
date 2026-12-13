from django.db import migrations, models


def mark_legacy_keyboards(apps, schema_editor):
    # 旧版没有投递摘要。保留可能仍显示的键盘，不能把旧私聊当作已成功收起。
    db = schema_editor.connection.alias
    buttons = apps.get_model("botcore", "TelegramBotButton").objects.using(db)
    links = apps.get_model("botcore", "TelegramBotUser").objects.using(db)
    links.filter(
        private_seen=True, keyboard_digest="",
        bot_id__in=buttons.filter(placement="keyboard").order_by().values("bot_id"),
    ).update(keyboard_digest="legacy")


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
        migrations.RunPython(mark_legacy_keyboards, migrations.RunPython.noop),
    ]
