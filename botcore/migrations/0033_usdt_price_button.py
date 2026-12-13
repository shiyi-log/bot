from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def check_price_rollback(apps, schema_editor):
    db = schema_editor.connection.alias
    buttons = apps.get_model("botcore", "TelegramBotButton").objects.using(db)
    if buttons.filter(module="usdt_price").exists():
        raise IrreversibleError(
            "旧版无法识别实时 U 价按钮，停用的按钮也会影响列表。"
            "请先备份配置，在新版后台将这些按钮改为旧版支持的模块或删除，再重试回退。"
        )

    # 即使没有配置按钮，/uprice 也会产生旧版无法续发的查询或消息编辑回执。
    receipts = apps.get_model("botcore", "TelegramUpdateReceipt").objects.using(db)
    pending = receipts.exclude(pending_replies=[]).values_list("pending_replies", flat=True)
    for replies in pending.iterator():
        if not isinstance(replies, list):
            continue
        if any(
            isinstance(reply, dict) and ("price_request" in reply or "edit_message_id" in reply)
            for reply in replies
        ):
            raise IrreversibleError("仍有实时 U 价待发消息，请先用新版处理完这些回执，再重试回退。")


class Migration(migrations.Migration):
    dependencies = [
        ("botcore", "0032_telegrambotuser_keyboard_digest"),
    ]

    operations = [
        migrations.AlterField(
            model_name="telegrambotbutton",
            name="module",
            field=models.CharField(
                blank=True,
                choices=[
                    ("tron_monitor", "TRON 地址监控"),
                    ("usdt_price", "实时 U 价"),
                    ("profile", "个人中心"),
                    ("recharge", "充值"),
                    ("balance", "余额明细"),
                    ("orders", "我的订单"),
                    ("shop", "商城"),
                    ("welcome", "欢迎消息"),
                    ("clone", "机器人克隆"),
                ],
                default="",
                max_length=16,
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, check_price_rollback),
    ]
