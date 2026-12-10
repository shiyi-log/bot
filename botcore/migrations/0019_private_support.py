import django.db.models.deletion
import django.utils.timezone
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0018_tron_subscriptions'),
    ]

    operations = [
        migrations.AddField(
            model_name='telegrambot',
            name='private_support_retry_at',
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
        migrations.CreateModel(
            name='BotSupportSettings',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('telegram_bot_id', models.PositiveBigIntegerField()),
                ('admin_chat_ids', models.JSONField(default=list)),
                ('bot', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='support_settings', to='botcore.telegrambot')),
            ],
        ),
        migrations.CreateModel(
            name='PrivateSupportTask',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('telegram_bot_id', models.PositiveBigIntegerField()),
                ('update_id', models.PositiveBigIntegerField()),
                ('kind', models.CharField(choices=[('forward', '转发用户消息'), ('reply', '回复用户'), ('lookup', '实时查询地址'), ('notice', '投递结果提示')], max_length=8)),
                ('chat_id', models.PositiveBigIntegerField()),
                ('actor_chat_id', models.PositiveBigIntegerField(default=0)),
                ('source_message_id', models.PositiveBigIntegerField(blank=True, null=True)),
                ('target_message_id', models.PositiveBigIntegerField(blank=True, null=True)),
                ('payload', models.JSONField(default=dict)),
                ('reference', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('status', models.CharField(choices=[('pending', '待处理'), ('sent', '已发送'), ('failed', '发送失败'), ('cancelled', '已取消')], default='pending', max_length=9)),
                ('attempts', models.PositiveSmallIntegerField(default=0)),
                ('next_attempt_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('lease_id', models.UUIDField(blank=True, null=True)),
                ('lease_until', models.DateTimeField(blank=True, null=True)),
                ('header_message_id', models.PositiveBigIntegerField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('finished_at', models.DateTimeField(blank=True, null=True)),
                ('bot', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='private_support_tasks', to='botcore.telegrambot')),
            ],
        ),
        migrations.CreateModel(
            name='SupportReplyLink',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('telegram_bot_id', models.PositiveBigIntegerField()),
                ('admin_chat_id', models.PositiveBigIntegerField()),
                ('admin_message_id', models.PositiveBigIntegerField()),
                ('user_chat_id', models.PositiveBigIntegerField()),
                ('user_message_id', models.PositiveBigIntegerField()),
                ('expires_at', models.DateTimeField(db_index=True)),
                ('bot', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='support_reply_links', to='botcore.telegrambot')),
                ('forward_task', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='reply_links', to='botcore.privatesupporttask')),
            ],
        ),
        migrations.CreateModel(
            name='SupportReplyDraft',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('telegram_bot_id', models.PositiveBigIntegerField()),
                ('admin_chat_id', models.PositiveBigIntegerField()),
                ('expires_at', models.DateTimeField(db_index=True)),
                ('bot', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='support_reply_drafts', to='botcore.telegrambot')),
                ('link', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='botcore.supportreplylink')),
            ],
        ),
        migrations.AddIndex(
            model_name='privatesupporttask',
            index=models.Index(fields=['status', 'kind', 'next_attempt_at'], name='private_support_due_idx'),
        ),
        migrations.AddConstraint(
            model_name='privatesupporttask',
            constraint=models.UniqueConstraint(fields=('bot', 'telegram_bot_id', 'update_id', 'kind', 'chat_id'), name='unique_private_support_update_destination'),
        ),
        migrations.AddConstraint(
            model_name='supportreplylink',
            constraint=models.UniqueConstraint(fields=('bot', 'telegram_bot_id', 'admin_chat_id', 'admin_message_id'), name='unique_support_reply_target'),
        ),
        migrations.AddConstraint(
            model_name='supportreplydraft',
            constraint=models.UniqueConstraint(fields=('bot', 'telegram_bot_id', 'admin_chat_id'), name='unique_support_reply_draft_owner'),
        ),
    ]
