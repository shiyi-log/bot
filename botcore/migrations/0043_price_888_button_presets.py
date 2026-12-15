"""为 +888 新增直达按钮和多级预设，旧菜单默认使用原有布局。"""

from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError
from django.utils import timezone


SHORTCUTS = ("price_888_floor", "price_888_rate", "price_888_mine")


def check_price_preset_rollback(apps, schema_editor):
    database = schema_editor.connection.alias
    buttons = apps.get_model("botcore", "TelegramBotButton").objects.using(database)
    if buttons.filter(module__in=SHORTCUTS).exists():
        raise IrreversibleError("请先备份并移除或改配 +888 直达按钮，包括停用项及克隆副本。")
    configured = buttons.filter(module__in=("tron_monitor", "tron_price_888")).exclude(submenu={})
    for module, submenu in configured.values_list("module", "submenu").iterator():
        if module == "tron_price_888" or any(action.startswith("price_888.") for action in submenu):
            raise IrreversibleError("请先备份并恢复 +888 预设按钮，包括地址监控下的三级按钮。")
    drafts = apps.get_model("botcore", "TronSubscriptionDraft").objects.using(database)
    if drafts.filter(button_module__in=SHORTCUTS, expires_at__gt=timezone.now()).exists():
        raise IrreversibleError("请先取消 +888 直达按钮的输入或等待草稿过期，再回退。")


class Migration(migrations.Migration):
    dependencies = [("botcore", "0042_price_888_watch")]

    operations = [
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
                    ("price_888_floor", "地板价"),
                    ("price_888_rate", "汇率"),
                    ("price_888_mine", "我的监控"),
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
        migrations.AlterField(
            model_name="telegrambotbutton",
            name="submenu",
            field=models.JSONField(blank=True, db_default={}, default=dict, verbose_name="预设按钮"),
        ),
        migrations.RunPython(migrations.RunPython.noop, check_price_preset_rollback),
    ]
