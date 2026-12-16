"""为每个机器人增加独立的预设入口，已放置的按钮保留内容快照。"""

import botcore.db_fields
import django.db.models.deletion
from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def check_button_presets_rollback(apps, schema_editor):
    database = schema_editor.connection.alias
    presets = apps.get_model("botcore", "TelegramBotButtonPreset").objects.using(database)
    buttons = apps.get_model("botcore", "TelegramBotButton").objects.using(database)
    if presets.exists() or buttons.filter(module="preset").exists():
        raise IrreversibleError("请先备份并清理自定义预设及引用它们的按钮，包括停用项和克隆副本。")


class Migration(migrations.Migration):
    dependencies = [("botcore", "0044_order_handling")]

    operations = [
        migrations.AlterField(
            model_name="telegrambotbutton",
            name="module",
            field=models.CharField(
                blank=True, default="", max_length=16,
                choices=[
                    ("menu", "自定义菜单"),
                    ("preset", "自定义预设"),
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
        migrations.CreateModel(
            name="TelegramBotButtonPreset",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("text", botcore.db_fields.ExactCharField(max_length=64)),
                ("callback_text", models.TextField(blank=True, default="", max_length=4096, verbose_name="回调文案")),
                ("url", models.URLField(blank=True, max_length=500)),
                ("bot", models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE, related_name="button_presets", to="botcore.telegrambot",
                )),
            ],
            options={
                "ordering": ["id"],
                "constraints": [models.UniqueConstraint(fields=("bot", "text"), name="unique_bot_button_preset_text")],
            },
        ),
        migrations.AddField(
            model_name="telegrambotbutton",
            name="preset",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.RESTRICT, related_name="buttons",
                to="botcore.telegrambotbuttonpreset", verbose_name="预设入口",
            ),
        ),
        migrations.AddConstraint(
            model_name="telegrambotbutton",
            constraint=models.CheckConstraint(
                condition=models.Q(module="preset", preset__isnull=False)
                | (~models.Q(module="preset") & models.Q(preset__isnull=True)),
                name="telegram_button_preset_matches_module",
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, check_button_presets_rollback),
    ]
