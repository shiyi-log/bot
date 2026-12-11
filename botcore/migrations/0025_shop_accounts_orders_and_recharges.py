import botcore.db_fields
import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def protect_shop_data(apps, schema_editor):
    database = schema_editor.connection.alias
    for name in ("ShopAccount", "ShopProduct", "ShopReceivingAddress"):
        if apps.get_model("botcore", name).objects.using(database).exists():
            raise IrreversibleError("商城仍有数据，请使用升级前的兼容数据库备份回退。")
    buttons = apps.get_model("botcore", "TelegramBotButton").objects.using(database)
    buttons.filter(module="shop", enabled=True).update(enabled=False)


class Migration(migrations.Migration):

    dependencies = [
        ('botcore', '0024_profile_and_subscription_preferences'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterField(
            model_name='telegrambotbutton',
            name='module',
            field=models.CharField(blank=True, choices=[('tron_monitor', 'TRON 地址监控'), ('profile', '个人中心'), ('shop', '商城'), ('welcome', '欢迎消息'), ('clone', '机器人克隆')], default='', max_length=16),
        ),
        migrations.CreateModel(
            name='ShopAccount',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('telegram_bot_id', models.PositiveBigIntegerField()),
                ('trx_balance_sun', models.PositiveBigIntegerField(default=0)),
                ('usdt_balance_sun', models.PositiveBigIntegerField(default=0)),
                ('bot', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='shop_accounts', to='botcore.telegrambot')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='shop_accounts', to='botcore.telegramuser')),
            ],
        ),
        migrations.CreateModel(
            name='ShopOrder',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('public_id', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('request_id', models.UUIDField(editable=False)),
                ('product_name', models.CharField(max_length=128)),
                ('quantity', models.PositiveIntegerField()),
                ('currency', models.CharField(choices=[('TRX', 'TRX'), ('USDT', 'USDT')], max_length=4)),
                ('unit_price_sun', models.PositiveBigIntegerField()),
                ('total_sun', models.PositiveBigIntegerField()),
                ('status', models.CharField(choices=[('paid', '待交付'), ('delivered', '已交付')], default='paid', max_length=9)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('delivered_at', models.DateTimeField(blank=True, null=True)),
                ('account', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='orders', to='botcore.shopaccount')),
            ],
            options={
                'ordering': ['-id'],
            },
        ),
        migrations.CreateModel(
            name='ShopLedgerEntry',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('kind', models.CharField(choices=[('recharge', '充值入账'), ('order', '订单扣账')], max_length=8)),
                ('currency', models.CharField(choices=[('TRX', 'TRX'), ('USDT', 'USDT')], max_length=4)),
                ('amount_sun', models.BigIntegerField()),
                ('reference', botcore.db_fields.ExactCharField(max_length=160)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('account', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='ledger_entries', to='botcore.shopaccount')),
                ('order', models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='ledger_entry', to='botcore.shoporder')),
            ],
            options={
                'ordering': ['-id'],
            },
        ),
        migrations.CreateModel(
            name='ShopProduct',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=128)),
                ('description', models.CharField(blank=True, max_length=500)),
                ('currency', models.CharField(choices=[('TRX', 'TRX'), ('USDT', 'USDT')], max_length=4)),
                ('price_sun', models.PositiveBigIntegerField()),
                ('stock', models.PositiveIntegerField(blank=True, null=True)),
                ('enabled', models.BooleanField(default=True)),
                ('bot', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='shop_products', to='botcore.telegrambot')),
            ],
            options={
                'ordering': ['-id'],
            },
        ),
        migrations.AddField(
            model_name='shoporder',
            name='product',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='orders', to='botcore.shopproduct'),
        ),
        migrations.CreateModel(
            name='ShopQuote',
            fields=[
                ('public_id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('telegram_bot_id', models.PositiveBigIntegerField()),
                ('product_name', models.CharField(max_length=128)),
                ('quantity', models.PositiveSmallIntegerField()),
                ('currency', models.CharField(max_length=4)),
                ('price_sun', models.PositiveBigIntegerField()),
                ('expires_at', models.DateTimeField(db_index=True)),
                ('button', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='botcore.telegrambotbutton')),
                ('product', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='botcore.shopproduct')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='botcore.telegramuser')),
            ],
        ),
        migrations.CreateModel(
            name='ShopReceivingAddress',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('telegram_bot_id', models.PositiveBigIntegerField()),
                ('address', botcore.db_fields.ExactCharField(max_length=34, unique=True)),
                ('enabled', models.BooleanField(default=True)),
                ('bot', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='botcore.telegrambot')),
            ],
        ),
        migrations.CreateModel(
            name='ShopRechargeRequest',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('tx_id', models.CharField(db_index=True, max_length=64)),
                ('receiving_address', botcore.db_fields.ExactCharField(max_length=34)),
                ('redis_event_index', models.PositiveIntegerField(blank=True, null=True)),
                ('status', models.CharField(choices=[('pending', '待审核'), ('credited', '已入账'), ('rejected', '已拒绝')], default='pending', max_length=8)),
                ('currency', models.CharField(blank=True, max_length=4)),
                ('amount_sun', models.PositiveBigIntegerField(blank=True, null=True)),
                ('reviewed_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('account', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='recharges', to='botcore.shopaccount')),
                ('event', models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to='botcore.trontransferevent')),
                ('reviewed_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'ordering': ['-pk'],
            },
        ),
        migrations.AddConstraint(
            model_name='shopaccount',
            constraint=models.UniqueConstraint(fields=('bot', 'telegram_bot_id', 'user'), name='unique_shop_account_owner'),
        ),
        migrations.AddConstraint(
            model_name='shopaccount',
            constraint=models.CheckConstraint(condition=models.Q(('telegram_bot_id__gt', 0)), name='valid_shop_account_bot_identity'),
        ),
        migrations.AddConstraint(
            model_name='shopledgerentry',
            constraint=models.UniqueConstraint(fields=('kind', 'reference'), name='unique_shop_ledger_kind_reference'),
        ),
        migrations.AddConstraint(
            model_name='shopledgerentry',
            constraint=models.CheckConstraint(condition=models.Q(('currency__in', ['TRX', 'USDT']), models.Q(models.Q(('amount_sun__gt', 0), ('kind', 'recharge'), ('order__isnull', True)), models.Q(('amount_sun__lt', 0), ('kind', 'order'), ('order__isnull', False)), _connector='OR')), name='valid_shop_ledger_entry'),
        ),
        migrations.AddConstraint(
            model_name='shopproduct',
            constraint=models.CheckConstraint(condition=models.Q(('currency__in', ['TRX', 'USDT']), ('price_sun__gt', 0)), name='valid_shop_product_price'),
        ),
        migrations.AddConstraint(
            model_name='shoporder',
            constraint=models.UniqueConstraint(fields=('account', 'request_id'), name='unique_shop_order_request'),
        ),
        migrations.AddConstraint(
            model_name='shoporder',
            constraint=models.CheckConstraint(condition=models.Q(('currency__in', ['TRX', 'USDT']), ('quantity__gt', 0), ('total_sun__gt', 0), ('unit_price_sun__gt', 0)), name='valid_shop_order_amounts'),
        ),
        migrations.AddConstraint(
            model_name='shoporder',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('delivered_at__isnull', True), ('status', 'paid')), models.Q(('delivered_at__isnull', False), ('status', 'delivered')), _connector='OR'), name='valid_shop_order_delivery'),
        ),
        migrations.AddConstraint(
            model_name='shopquote',
            constraint=models.CheckConstraint(condition=models.Q(('currency__in', ('TRX', 'USDT')), ('price_sun__gt', 0), ('quantity__gt', 0), ('telegram_bot_id__gt', 0)), name='valid_shop_quote_terms'),
        ),
        migrations.AddConstraint(
            model_name='shopreceivingaddress',
            constraint=models.UniqueConstraint(fields=('bot', 'telegram_bot_id'), name='unique_shop_receiving_identity'),
        ),
        migrations.AddConstraint(
            model_name='shopreceivingaddress',
            constraint=models.CheckConstraint(condition=models.Q(('telegram_bot_id__gt', 0)), name='valid_shop_receiving_identity'),
        ),
        migrations.AddConstraint(
            model_name='shoprechargerequest',
            constraint=models.UniqueConstraint(fields=('account', 'tx_id'), name='unique_shop_recharge_account_tx'),
        ),
        migrations.AddConstraint(
            model_name='shoprechargerequest',
            constraint=models.UniqueConstraint(fields=('tx_id', 'redis_event_index'), name='unique_shop_recharge_redis_event'),
        ),
        migrations.AddConstraint(
            model_name='shoprechargerequest',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('amount_sun__gt', 0), ('amount_sun__isnull', False), ('currency__in', ['TRX', 'USDT']), ('reviewed_at__isnull', False), ('reviewed_by__isnull', False), ('status', 'credited'), models.Q(models.Q(('event__isnull', False), ('redis_event_index__isnull', True)), models.Q(('event__isnull', True), ('redis_event_index__isnull', False)), _connector='OR')), models.Q(('amount_sun__isnull', True), ('currency', ''), ('event__isnull', True), ('redis_event_index__isnull', True), ('reviewed_at__isnull', True), ('reviewed_by__isnull', True), ('status', 'pending')), models.Q(('amount_sun__isnull', True), ('currency', ''), ('event__isnull', True), ('redis_event_index__isnull', True), ('reviewed_at__isnull', False), ('reviewed_by__isnull', False), ('status', 'rejected')), _connector='OR'), name='valid_shop_recharge_review'),
        ),
        migrations.RunPython(migrations.RunPython.noop, protect_shop_data),
    ]
