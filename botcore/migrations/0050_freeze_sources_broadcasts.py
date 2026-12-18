import botcore.db_fields
import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0049_usdt_freeze_alerts'),
    ]

    operations = [
        migrations.AlterField(
            model_name='tronalert',
            name='alert_type',
            field=models.CharField(choices=[('resource_changed', 'Resource changed'), ('authorization_changed', 'Authorization changed'), ('permission_changed', 'Permission changed'), ('trc10_transfer', 'TRC10 transfer'), ('usdt_freeze_proposed', 'USDT 冻结提案'), ('usdt_frozen', 'USDT 已冻结'), ('usdt_freeze_pending', 'USDT 冻结调用待打包'), ('usdt_freeze_sentinel', 'TRONSentinel 冻结预警'), ('usdt_frozen_sentinel', 'TRONSentinel 报告已冻结')], db_index=True, max_length=32),
        ),
        migrations.CreateModel(
            name='TronFreezeBroadcast',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('telegram_bot_id', models.PositiveBigIntegerField()),
                ('chat_id', models.BigIntegerField()),
                ('address_value', botcore.db_fields.ExactCharField(max_length=34)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('address', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='freeze_broadcasts', to='botcore.tronaddress')),
                ('bot_group', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='freeze_broadcasts', to='botcore.telegrambotgroup')),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('address', 'bot_group'), name='unique_freeze_broadcast'), models.CheckConstraint(condition=models.Q(('chat_id__lt', 0), ('telegram_bot_id__gt', 0)), name='valid_freeze_broadcast_ids')],
            },
        ),
        migrations.CreateModel(
            name='TronFreezeSettings',
            fields=[
                ('id', models.PositiveSmallIntegerField(default=1, editable=False, primary_key=True, serialize=False)),
                ('version', models.UUIDField(default=uuid.uuid4, editable=False)),
                ('pending_enabled', models.BooleanField(default=False)),
                ('pending_since', models.DateTimeField(null=True)),
                ('sentinel_telegram_id', models.PositiveBigIntegerField(null=True)),
                ('sentinel_since', models.DateTimeField(null=True)),
                ('sentinel_account', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, to='botcore.telegramloginaccount')),
            ],
            options={
                'constraints': [models.CheckConstraint(condition=models.Q(('pk', 1)), name='single_freeze_configuration')],
            },
        ),
    ]
