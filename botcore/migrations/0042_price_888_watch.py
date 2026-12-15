"""增加 +888 独立到价提醒，复用原有的私聊监听输入互斥。"""

import uuid

import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def check_price_888_rollback(apps, schema_editor):
    database = schema_editor.connection.alias
    watches = apps.get_model("botcore", "Price888Watch").objects.using(database)
    if watches.exists():
        raise IrreversibleError("回退会丢失 +888 监控，请先备份并移除订阅，包含已暂停的订阅。")
    receipts = apps.get_model("botcore", "TelegramUpdateReceipt").objects.using(database)
    for replies in receipts.exclude(pending_replies=[]).values_list("pending_replies", flat=True).iterator():
        if any(isinstance(reply, dict) and "price_888_request" in reply for reply in replies):
            raise IrreversibleError("请先用新版处理完 +888 待发报价，再回退。")
    drafts = apps.get_model("botcore", "TronSubscriptionDraft").objects.using(database).filter(action="price_888")
    if drafts.filter(expires_at__gt=django.utils.timezone.now()).exists():
        raise IrreversibleError("请先取消 +888 阈值输入或等待输入过期，再回退。")
    drafts.delete()


class Migration(migrations.Migration):
    dependencies = [("botcore", "0041_monitor_button_shortcuts")]

    operations = [
        migrations.CreateModel(
            name="Price888Watch",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("telegram_bot_id", models.PositiveBigIntegerField()),
                ("no_four", models.BooleanField(default=False)),
                ("currency", models.CharField(choices=[("TON", "TON"), ("USD", "美元")], max_length=3)),
                ("threshold", models.DecimalField(decimal_places=2, max_digits=14)),
                ("enabled", models.BooleanField(default=True)),
                ("triggered", models.BooleanField(default=False)),
                ("revision", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ("next_check_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("lease_id", models.UUIDField(null=True)),
                ("bot", models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE, related_name="price_888_watches", to="botcore.telegrambot",
                )),
                ("user", models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE, related_name="price_888_watches", to="botcore.telegramuser",
                )),
            ],
            options={
                "indexes": [models.Index(fields=["enabled", "next_check_at"], name="price888_due_idx")],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("bot", "telegram_bot_id", "user", "no_four", "currency"), name="unique_price888_watch",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(telegram_bot_id__gt=0, threshold__gt=0, currency__in=["TON", "USD"]),
                        name="valid_price888_watch",
                    ),
                ],
            },
        ),
        migrations.AlterField(
            model_name="tronsubscriptiondraft",
            name="button",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, to="botcore.telegrambotbutton"),
        ),
        migrations.AddConstraint(
            model_name="tronsubscriptiondraft",
            constraint=models.CheckConstraint(
                condition=models.Q(button__isnull=False) | models.Q(action="price_888", button_module=""),
                name="subscription_draft_source",
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, check_price_888_rollback),
    ]
