import botcore.commerce.recharges
import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError
from django.db.models.functions import Concat, Cast


def number_historical_requests(apps, schema_editor):
    # 先逐行填入稳定且互不相同的旧单号，再启用唯一约束和新单默认值。
    orders = apps.get_model("botcore", "ShopRechargeRequest").objects.using(schema_editor.connection.alias)
    orders.filter(order_number__isnull=True).update(
        order_number=Concat(models.Value("RCL"), Cast("pk", models.CharField())),
    )


def protect_automatic_orders(apps, schema_editor):
    db = schema_editor.connection.alias
    orders = apps.get_model("botcore", "ShopRechargeRequest").objects.using(db)
    drafts = apps.get_model("botcore", "ShopRechargeDraft").objects.using(db)
    if orders.filter(expected_amount_sun__isnull=False).exists() or drafts.exclude(currency="").exists():
        raise IrreversibleError("已有自动充值订单或金额输入草稿，旧版无法保留这些数据，请停止回退并核对备份。")


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0033_usdt_price_button'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='ShopRechargeNotification',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('balance_sun', models.PositiveBigIntegerField()),
                ('status', models.CharField(choices=[('pending', '待发送'), ('sending', '发送中'), ('sent', '已发送')], default='pending', max_length=7)),
                ('attempts', models.PositiveIntegerField(default=0)),
                ('next_attempt_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('lease_id', models.UUIDField(blank=True, null=True)),
                ('last_error', models.CharField(blank=True, max_length=80)),
                ('sent_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.RemoveConstraint(
            model_name='shoprechargerequest',
            name='valid_shop_recharge_review',
        ),
        migrations.AddField(
            model_name='shoprechargedraft',
            name='currency',
            field=models.CharField(blank=True, choices=[('TRX', 'TRX'), ('USDT', 'USDT')], db_default='', default='', max_length=4),
        ),
        migrations.AddField(
            model_name='shoprechargerequest',
            name='block_number',
            field=models.PositiveBigIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='shoprechargerequest',
            name='block_timestamp',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='shoprechargerequest',
            name='credited_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='shoprechargerequest',
            name='expected_amount_sun',
            field=models.PositiveBigIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='shoprechargerequest',
            name='expires_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='shoprechargerequest',
            name='order_number',
            field=models.CharField(editable=False, max_length=32, null=True),
        ),
        migrations.RunPython(number_historical_requests, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='shoprechargerequest',
            name='order_number',
            field=models.CharField(default=botcore.commerce.recharges.new_recharge_number, editable=False, max_length=32, unique=True),
        ),
        migrations.AddField(
            model_name='shoprechargerequest',
            name='requested_amount_sun',
            field=models.PositiveBigIntegerField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name='shoprechargerequest',
            name='status',
            field=models.CharField(choices=[('pending', '待审核'), ('credited', '已入账'), ('rejected', '已拒绝'), ('expired', '已过期')], default='pending', max_length=8),
        ),
        migrations.AlterField(
            model_name='shoprechargerequest',
            name='tx_id',
            field=models.CharField(blank=True, db_index=True, max_length=64, null=True),
        ),
        migrations.AddIndex(
            model_name='shoprechargerequest',
            index=models.Index(fields=['status', 'expires_at'], name='shop_recharge_expiry'),
        ),
        migrations.AddConstraint(
            model_name='shoprechargerequest',
            constraint=models.UniqueConstraint(fields=('receiving_address', 'currency', 'expected_amount_sun'), name='unique_shop_recharge_amount'),
        ),
        migrations.AddConstraint(
            model_name='shoprechargerequest',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('block_number__isnull', True), ('block_timestamp__isnull', True), ('credited_at__isnull', True), ('expected_amount_sun__isnull', True), ('expires_at__isnull', True), ('requested_amount_sun__isnull', True), ('tx_id__isnull', False), models.Q(models.Q(('amount_sun__gt', 0), ('amount_sun__isnull', False), ('currency__in', ['TRX', 'USDT']), ('status', 'credited'), ('reviewed_at__isnull', False), ('reviewed_by__isnull', False), models.Q(models.Q(('event__isnull', False), ('redis_event_index__isnull', True)), models.Q(('event__isnull', True), ('redis_event_index__isnull', False)), _connector='OR')), models.Q(('amount_sun__isnull', True), ('currency', ''), ('event__isnull', True), ('redis_event_index__isnull', True), models.Q(models.Q(('reviewed_at__isnull', True), ('reviewed_by__isnull', True), ('status', 'pending')), models.Q(('status', 'rejected'), ('reviewed_at__isnull', False), ('reviewed_by__isnull', False)), _connector='OR')), _connector='OR')), models.Q(('currency__in', ['TRX', 'USDT']), ('event__isnull', True), ('expected_amount_sun__gt', models.F('requested_amount_sun')), ('expected_amount_sun__isnull', False), ('expires_at__gt', models.F('created_at')), ('expires_at__isnull', False), ('requested_amount_sun__gt', 0), ('requested_amount_sun__isnull', False), ('reviewed_at__isnull', True), ('reviewed_by__isnull', True), models.Q(models.Q(('amount_sun__isnull', True), ('block_number__isnull', True), ('block_timestamp__isnull', True), ('credited_at__isnull', True), ('redis_event_index__isnull', True), ('status__in', ['pending', 'expired']), ('tx_id__isnull', True)), models.Q(('amount_sun', models.F('expected_amount_sun')), ('amount_sun__isnull', False), ('block_number__gt', 0), ('block_number__isnull', False), ('block_timestamp__gte', models.F('created_at')), ('block_timestamp__isnull', False), ('block_timestamp__lt', models.F('expires_at')), ('credited_at__isnull', False), ('redis_event_index__isnull', False), ('status', 'credited'), ('tx_id__isnull', False)), _connector='OR')), _connector='OR'), name='valid_shop_recharge_state'),
        ),
        migrations.AddField(
            model_name='shoprechargenotification',
            name='recharge',
            field=models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='notification', to='botcore.shoprechargerequest'),
        ),
        migrations.AddIndex(
            model_name='shoprechargenotification',
            index=models.Index(fields=['status', 'next_attempt_at'], name='shop_recharge_notice_due'),
        ),
        migrations.AddConstraint(
            model_name='shoprechargenotification',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('lease_id__isnull', True), ('sent_at__isnull', True), ('status', 'pending')), models.Q(('lease_id__isnull', False), ('sent_at__isnull', True), ('status', 'sending')), models.Q(('lease_id__isnull', True), ('sent_at__isnull', False), ('status', 'sent')), _connector='OR'), name='valid_shop_recharge_notice'),
        ),
        migrations.RunPython(migrations.RunPython.noop, protect_automatic_orders),
    ]
