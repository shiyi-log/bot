import botcore.db_fields
import django.db.models.deletion
from django.db import migrations, models


def disable_wallet_buttons(apps, schema_editor):
    buttons = apps.get_model("botcore", "TelegramBotButton").objects.using(schema_editor.connection.alias)
    buttons.filter(module__in=("recharge", "balance", "orders"), enabled=True).update(enabled=False)


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0027_trc10_transfer_alert'),
    ]

    operations = [
        migrations.AlterField(
            model_name='telegrambotbutton',
            name='module',
            field=models.CharField(blank=True, choices=[('tron_monitor', 'TRON 地址监控'), ('profile', '个人中心'), ('recharge', '充值'), ('balance', '余额明细'), ('orders', '我的订单'), ('shop', '商城'), ('welcome', '欢迎消息'), ('clone', '机器人克隆')], default='', max_length=16),
        ),
        migrations.CreateModel(
            name='ShopRechargeDraft',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('telegram_bot_id', models.PositiveBigIntegerField()),
                ('telegram_user_id', models.PositiveBigIntegerField()),
                ('button_id', models.PositiveBigIntegerField()),
                ('module', models.CharField(max_length=16)),
                ('receiving_address', botcore.db_fields.ExactCharField(max_length=34)),
                ('expires_at', models.DateTimeField()),
                ('bot', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='botcore.telegrambot')),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('bot', 'telegram_bot_id', 'telegram_user_id'), name='unique_shop_recharge_draft_owner')],
            },
        ),
        migrations.RunPython(migrations.RunPython.noop, disable_wallet_buttons),
    ]
