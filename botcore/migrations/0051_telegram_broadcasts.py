import hashlib
import json
from itertools import groupby

import django.db.models.deletion
from django.db import migrations, models


def confirmed_keyboards(apps, db, bot_id, identity):
    # 按旧版下发格式重算摘要。布局已经改变或仅有 legacy 标记时不能推断历史身份。
    buttons = apps.get_model("botcore", "TelegramBotButton").objects.using(db)
    entries = buttons.filter(bot_id=bot_id, enabled=True, placement="keyboard").order_by(
        "parent_id", "row", "position", "id",
    ).values("parent_id", "row", "text")
    for parent, group in groupby(entries, key=lambda item: item["parent_id"]):
        layout = [
            [{"text": item["text"]} for item in items]
            for _, items in groupby(group, key=lambda item: item["row"])
        ]
        if parent:
            layout.append([{"text": "↩️ 返回上级"}])
        markup = {"keyboard": layout, "resize_keyboard": True}
        serialized = json.dumps([identity, markup], ensure_ascii=False, sort_keys=True)
        yield hashlib.sha256(serialized.encode()).hexdigest()


def confirm_private_contacts(apps, schema_editor):
    # 0026 也标记了旧群成员。只用能对应当前机器人身份和私聊用户的业务记录补齐来源。
    db = schema_editor.connection.alias
    bots = apps.get_model("botcore", "TelegramBot").objects.using(db)
    links = apps.get_model("botcore", "TelegramBotUser").objects.using(db)
    tasks = apps.get_model("botcore", "PrivateSupportTask").objects.using(db)
    for bot_id, identity in bots.filter(telegram_id__gt=0).values_list("pk", "telegram_id").iterator():
        scope = {"bot_id": bot_id, "telegram_bot_id": identity}
        evidence = models.Q(keyboard_digest__in=list(confirmed_keyboards(apps, db, bot_id, identity)))
        evidence |= models.Q(user__telegram_id__in=tasks.filter(
            **scope, actor_chat_id__gt=0, kind__in=["forward", "reply", "lookup"],
        ).values("actor_chat_id"))
        for model in ("TronSubscription", "BarkBinding", "Price888Watch", "ShopAccount"):
            owners = apps.get_model("botcore", model).objects.using(db).filter(**scope)
            evidence |= models.Q(user_id__in=owners.order_by().values("user_id"))
        links.filter(evidence, bot_id=bot_id, private_seen=True).update(private_telegram_bot_id=identity)


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0050_modules_and_lightsail'),
    ]

    operations = [
        migrations.AddField(
            model_name='telegrambotuser',
            name='private_telegram_bot_id',
            field=models.PositiveBigIntegerField(editable=False, null=True),
        ),
        migrations.RunPython(confirm_private_contacts, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='operationlog',
            name='action',
            field=models.CharField(choices=[('create', '创建'), ('update', '更新'), ('delete', '删除'), ('clone', '克隆'), ('cancel', '取消'), ('login_start', '发起登录'), ('login_code', '提交验证码'), ('login_password', '提交二级密码'), ('check', '检查'), ('instance_action', '实例操作'), ('update_settings', '更新设置')], max_length=20),
        ),
        migrations.AlterField(
            model_name='operationlog',
            name='resource',
            field=models.CharField(choices=[('bots', '机器人'), ('broadcasts', '消息群发'), ('bot-buttons', '机器人按钮'), ('telegram-accounts', 'Telegram 账号'), ('tron-addresses', 'TRON 地址'), ('shop-products', '商城商品'), ('settings', '运行设置'), ('modules', '模块管理'), ('aws-accounts', 'AWS 账号'), ('lightsail', 'AWS 光帆')], max_length=20),
        ),
        migrations.CreateModel(
            name='TelegramBroadcast',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('request_id', models.UUIDField(editable=False, unique=True)),
                ('telegram_bot_id', models.PositiveBigIntegerField()),
                ('text', models.TextField(max_length=4096)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('cancelled_at', models.DateTimeField(null=True)),
                ('retry_at', models.DateTimeField(null=True)),
                ('bot', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='broadcasts', to='botcore.telegrambot')),
            ],
            options={
                'ordering': ['-id'],
            },
        ),
        migrations.CreateModel(
            name='BroadcastDelivery',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('chat_id', models.PositiveBigIntegerField()),
                ('status', models.CharField(choices=[('pending', '待发送'), ('sending', '发送中'), ('sent', '已发送'), ('failed', '发送失败'), ('unknown', '结果未知'), ('cancelled', '已取消')], default='pending', max_length=9)),
                ('sending_until', models.DateTimeField(null=True)),
                ('broadcast', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='deliveries', to='botcore.telegrambroadcast')),
            ],
            options={
                'indexes': [models.Index(fields=['status', 'sending_until'], name='broadcast_pending_idx')],
                'constraints': [models.UniqueConstraint(fields=('broadcast', 'chat_id'), name='unique_broadcast_recipient'), models.CheckConstraint(condition=models.Q(('chat_id__gt', 0)), name='valid_broadcast_recipient')],
            },
        ),
    ]
