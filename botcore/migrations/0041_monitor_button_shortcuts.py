"""让地址监控的各个入口可独立配置，保留旧菜单和正在等待输入的草稿。"""

from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError
from django.utils import timezone


def check_shortcut_rollback(apps, schema_editor):
    database = schema_editor.connection.alias
    buttons = apps.get_model("botcore", "TelegramBotButton").objects.using(database)
    if buttons.filter(module__in=(
        "tron_transfer", "tron_resource", "tron_gram", "tron_price_888",
        "tron_threshold", "tron_addresses", "tron_bark",
    )).exists():
        raise IrreversibleError("请先备份并移除或改配所有地址监控直达按钮，包括停用项及克隆副本。")
    drafts = apps.get_model("botcore", "TronSubscriptionDraft").objects.using(database)
    if drafts.exclude(button_module="tron_monitor").filter(expires_at__gt=timezone.now()).exists():
        raise IrreversibleError("请先取消地址监控直达按钮的输入或等待草稿过期，再回退。")


class Migration(migrations.Migration):
    dependencies = [
        ("botcore", "0040_merge_button_notifications"),
    ]

    operations = [
        migrations.AddField(
            model_name="tronsubscriptiondraft",
            name="button_module",
            field=models.CharField(db_default="tron_monitor", default="tron_monitor", max_length=16),
        ),
        migrations.AlterField(
            model_name="telegrambotbutton",
            name="module",
            field=models.CharField(
                blank=True, default="", max_length=16,
                choices=[
                    ("menu", "自定义菜单"),
                    ("tron_monitor", "TRON 地址监控"),
                    ("tron_transfer", "转账监听"),
                    ("tron_resource", "资源监听"),
                    ("tron_gram", "gram地址监听"),
                    ("tron_price_888", "888价格监听"),
                    ("tron_threshold", "监听阈值设置"),
                    ("tron_addresses", "地址管理"),
                    ("tron_bark", "Bark 通知"),
                    ("notifications", "通知管理"),
                    ("usdt_price", "实时 U 价"),
                    ("user_id", "查询用户 ID"),
                    ("group_id", "查询群组 ID"),
                    ("channel_id", "查询频道 ID"),
                    ("profile", "个人中心"),
                    ("recharge", "充值"),
                    ("balance", "余额明细"),
                    ("orders", "我的订单"),
                    ("shop", "商城"),
                    ("welcome", "欢迎消息"),
                    ("clone", "机器人克隆"),
                ],
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, check_shortcut_rollback),
    ]
