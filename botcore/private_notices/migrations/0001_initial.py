import django.db.models.deletion
import django.utils.timezone
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ('botcore', '0003_telegrambot_telegrambotbutton_telegrambotuser_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='PrivateConnection',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('telegram_bot_id', models.PositiveBigIntegerField()),
                ('owner_id', models.PositiveBigIntegerField()),
                ('connection_hash', models.CharField(max_length=64)),
                ('active', models.BooleanField(default=False)),
                ('last_update_id', models.PositiveBigIntegerField(default=0)),
                ('updated_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('revision', models.UUIDField(default=uuid.uuid4, editable=False)),
                ('include_words', models.TextField(blank=True, editable=False)),
                ('exclude_words', models.TextField(blank=True, editable=False)),
                ('quiet_start', models.PositiveSmallIntegerField(null=True)),
                ('quiet_end', models.PositiveSmallIntegerField(null=True)),
                ('bot', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='botcore.telegrambot')),
            ],
        ),
        migrations.CreateModel(
            name='NoticeChannel',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('channel', models.CharField(choices=[('bark', 'Bark'), ('pushplus', 'PushPlus'), ('email', '邮件'), ('webhook', 'Webhook')], max_length=12)),
                ('target', models.TextField(editable=False)),
                ('revision', models.UUIDField(default=uuid.uuid4, editable=False)),
                ('enabled', models.BooleanField(default=False)),
                ('enabled_at', models.DateTimeField(null=True)),
                ('mode', models.CharField(choices=[('private', '隐私'), ('summary', '摘要'), ('full', '正文')], default='private', max_length=12)),
                ('connection', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='channels', to='private_notices.privateconnection')),
            ],
        ),
        migrations.CreateModel(
            name='PrivateDelivery',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('revision', models.UUIDField()),
                ('event_id', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('message_hash', models.CharField(max_length=64, null=True)),
                ('is_test', models.BooleanField(default=False)),
                ('body', models.TextField(blank=True, editable=False)),
                ('status', models.CharField(choices=[('pending', '待发送'), ('sent', '已受理'), ('failed', '失败'), ('cancelled', '已取消')], default='pending', max_length=10)),
                ('error_code', models.CharField(blank=True, max_length=64)),
                ('attempts', models.PositiveSmallIntegerField(default=0)),
                ('next_attempt_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('lease_id', models.UUIDField(null=True)),
                ('lease_until', models.DateTimeField(null=True)),
                ('created_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('finished_at', models.DateTimeField(null=True)),
                ('route', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='deliveries', to='private_notices.noticechannel')),
            ],
        ),
        migrations.AddConstraint(
            model_name='privateconnection',
            constraint=models.UniqueConstraint(fields=('bot', 'telegram_bot_id', 'owner_id'), name='pn_owner'),
        ),
        migrations.AddConstraint(
            model_name='privateconnection',
            constraint=models.UniqueConstraint(fields=('bot', 'telegram_bot_id', 'connection_hash'), name='pn_connection'),
        ),
        migrations.AddConstraint(
            model_name='noticechannel',
            constraint=models.UniqueConstraint(fields=('connection', 'channel'), name='pn_one_target_per_channel'),
        ),
        migrations.AddIndex(
            model_name='privatedelivery',
            index=models.Index(fields=['status', 'next_attempt_at'], name='pn_due'),
        ),
        migrations.AddIndex(
            model_name='privatedelivery',
            index=models.Index(fields=['finished_at'], name='pn_finished'),
        ),
        migrations.AddConstraint(
            model_name='privatedelivery',
            constraint=models.UniqueConstraint(fields=('route', 'message_hash'), name='pn_once_per_route'),
        ),
    ]
