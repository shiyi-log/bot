import django.db.models.deletion
import django.utils.timezone
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0017_operation_logs'),
    ]

    operations = [
        migrations.AddField(
            model_name='telegrambot',
            name='tron_notification_retry_at',
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name='tronaddress',
            name='admin_managed',
            field=models.BooleanField(default=True, editable=False),
        ),
        migrations.AddField(
            model_name='tronaddress',
            name='resource_sampled_at',
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
        migrations.CreateModel(
            name='TronSubscription',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('telegram_bot_id', models.PositiveBigIntegerField()),
                ('transfer_started_at', models.DateTimeField(blank=True, null=True)),
                ('resource_started_at', models.DateTimeField(blank=True, null=True)),
                ('usdt_threshold_sun', models.PositiveBigIntegerField(default=1000000)),
                ('trx_threshold_sun', models.PositiveBigIntegerField(default=1000000)),
                ('energy_threshold', models.PositiveBigIntegerField(default=1)),
                ('bandwidth_threshold', models.PositiveBigIntegerField(default=1)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('address', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='subscriptions', to='botcore.tronaddress')),
                ('bot', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='tron_subscriptions', to='botcore.telegrambot')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='tron_subscriptions', to='botcore.telegramuser')),
            ],
        ),
        migrations.CreateModel(
            name='TronNotification',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('kind', models.CharField(choices=[('transfer', '转账提醒'), ('resource', '资源提醒')], max_length=8)),
                ('source_id', models.PositiveBigIntegerField()),
                ('observed_at', models.DateTimeField()),
                ('text', models.TextField()),
                ('status', models.CharField(choices=[('pending', '待发送'), ('sent', '已发送'), ('failed', '发送失败'), ('cancelled', '已取消')], default='pending', max_length=9)),
                ('attempts', models.PositiveSmallIntegerField(default=0)),
                ('next_attempt_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('lease_id', models.UUIDField(blank=True, null=True)),
                ('lease_until', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('finished_at', models.DateTimeField(blank=True, null=True)),
                ('subscription', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='notifications', to='botcore.tronsubscription')),
            ],
        ),
        migrations.CreateModel(
            name='TronSubscriptionDraft',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('telegram_bot_id', models.PositiveBigIntegerField()),
                ('telegram_user_id', models.PositiveBigIntegerField()),
                ('action', models.CharField(max_length=20)),
                ('expires_at', models.DateTimeField()),
                ('metric', models.CharField(blank=True, max_length=16)),
                ('nonce', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('bot', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='tron_subscription_drafts', to='botcore.telegrambot')),
                ('button', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='botcore.telegrambotbutton')),
                ('subscription', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, to='botcore.tronsubscription')),
            ],
        ),
        migrations.AddConstraint(
            model_name='tronsubscription',
            constraint=models.UniqueConstraint(fields=('bot', 'telegram_bot_id', 'user', 'address'), name='unique_tron_subscription_owner_address'),
        ),
        migrations.AddConstraint(
            model_name='tronsubscription',
            constraint=models.CheckConstraint(condition=models.Q(('telegram_bot_id__gt', 0), ('trx_threshold_sun__gt', 0), ('usdt_threshold_sun__gt', 0)), name='valid_tron_subscription_identity_amounts'),
        ),
        migrations.AddIndex(
            model_name='tronnotification',
            index=models.Index(fields=['status', 'next_attempt_at'], name='tron_notice_due_idx'),
        ),
        migrations.AddConstraint(
            model_name='tronnotification',
            constraint=models.UniqueConstraint(fields=('subscription', 'kind', 'source_id'), name='unique_tron_notice_subscription_event'),
        ),
        migrations.AddConstraint(
            model_name='tronsubscriptiondraft',
            constraint=models.UniqueConstraint(fields=('bot', 'telegram_bot_id', 'telegram_user_id'), name='unique_tron_subscription_draft_owner'),
        ),
    ]
