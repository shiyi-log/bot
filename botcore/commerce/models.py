from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

from botcore.db_fields import ExactCharField


MAX_SUBSCRIPTION_DAYS = 3650
DEFAULT_PRODUCT_SORT_ORDER = 100


class ShopCurrency(models.TextChoices):
    TRX = "TRX", "TRX"
    USDT = "USDT", "USDT"


class OrderHandlingStatus(models.TextChoices):
    UNHANDLED = "unhandled", "未处理"
    PROCESSING = "processing", "处理中"
    HANDLED = "handled", "已处理"


class ShopRechargeDraft(models.Model):
    """只保存一次私聊输入的来源和已展示的地址，提交或取消即删除。"""

    bot = models.ForeignKey("botcore.TelegramBot", on_delete=models.CASCADE)
    telegram_bot_id = models.PositiveBigIntegerField()
    telegram_user_id = models.PositiveBigIntegerField()
    # 入口被删除时仍需拦住本次输入，避免充值内容退回客服转发。
    button_id = models.PositiveBigIntegerField()
    module = models.CharField(max_length=16)
    receiving_address = ExactCharField(max_length=34)
    currency = models.CharField(max_length=4, blank=True, default="", db_default="", choices=ShopCurrency.choices)
    expires_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["bot", "telegram_bot_id", "telegram_user_id"], name="unique_shop_recharge_draft_owner",
            ),
        ]


class ShopAccount(models.Model):
    bot = models.ForeignKey("botcore.TelegramBot", on_delete=models.PROTECT, related_name="shop_accounts")
    telegram_bot_id = models.PositiveBigIntegerField()
    user = models.ForeignKey("botcore.TelegramUser", on_delete=models.PROTECT, related_name="shop_accounts")
    trx_balance_sun = models.PositiveBigIntegerField(default=0)
    usdt_balance_sun = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["bot", "telegram_bot_id", "user"], name="unique_shop_account_owner",
            ),
            models.CheckConstraint(condition=Q(telegram_bot_id__gt=0), name="valid_shop_account_bot_identity"),
        ]

    def __str__(self) -> str:
        return f"商城账户 #{self.pk}"


class ShopProduct(models.Model):
    bot = models.ForeignKey("botcore.TelegramBot", on_delete=models.PROTECT, related_name="shop_products")
    create_request_id = models.UUIDField(null=True, unique=True, editable=False)
    create_request_digest = models.CharField(max_length=64, blank=True, default="", db_default="", editable=False)
    name = models.CharField(max_length=128)
    description = models.CharField(max_length=500, blank=True)
    currency = models.CharField(max_length=4, choices=ShopCurrency.choices)
    price_sun = models.PositiveBigIntegerField()
    stock = models.PositiveIntegerField(null=True, blank=True)
    sort_order = models.PositiveIntegerField(
        "排序", default=DEFAULT_PRODUCT_SORT_ORDER, db_default=DEFAULT_PRODUCT_SORT_ORDER,
        validators=[MaxValueValidator(2**31 - 1)],
    )
    subscription_days = models.PositiveSmallIntegerField(
        "每份订阅天数", default=0, db_default=0, validators=[MaxValueValidator(MAX_SUBSCRIPTION_DAYS)],
    )
    enabled = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort_order", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(currency__in=ShopCurrency.values, price_sun__gt=0), name="valid_shop_product_price",
            ),
            models.CheckConstraint(
                condition=Q(subscription_days__lte=MAX_SUBSCRIPTION_DAYS), name="valid_shop_product_days",
            ),
        ]

    def edit_snapshot(self) -> list:
        """管理端提交前核对商品配置和实时库存。"""
        return [
            self.pk, self.bot_id, self.name, self.description, self.currency,
            self.price_sun, self.stock, self.enabled, self.subscription_days, self.sort_order,
        ]

    def validate_subscription_days_change(self, days: int) -> None:
        if self.pk and bool(days) != bool(self.subscription_days):
            raise ValidationError({"subscription_days": "普通商品和订阅套餐不能相互转换，请新建商品。"})

    def __str__(self) -> str:
        return self.name


class ShopOrder(models.Model):
    class Status(models.TextChoices):
        PAID = "paid", "待交付"
        DELIVERED = "delivered", "已交付"

    account = models.ForeignKey(ShopAccount, on_delete=models.PROTECT, related_name="orders")
    public_id = models.UUIDField(default=uuid4, unique=True, editable=False)
    request_id = models.UUIDField(editable=False)
    product = models.ForeignKey(ShopProduct, on_delete=models.PROTECT, related_name="orders")
    product_name = models.CharField(max_length=128)
    quantity = models.PositiveIntegerField()
    currency = models.CharField(max_length=4, choices=ShopCurrency.choices)
    unit_price_sun = models.PositiveBigIntegerField()
    total_sun = models.PositiveBigIntegerField()
    status = models.CharField(max_length=9, choices=Status.choices, default=Status.PAID)
    handling_status = models.CharField(
        max_length=10, choices=OrderHandlingStatus.choices, editable=False,
        default=OrderHandlingStatus.UNHANDLED, db_default=OrderHandlingStatus.UNHANDLED,
    )
    handling_version = models.PositiveIntegerField(default=0, db_default=0, editable=False)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    delivered_at = models.DateTimeField(null=True, blank=True)
    subscription_days = models.PositiveSmallIntegerField(default=0, db_default=0)
    subscription_starts_at = models.DateTimeField(null=True, blank=True)
    subscription_expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-id"]
        constraints = [
            models.UniqueConstraint(fields=["account", "request_id"], name="unique_shop_order_request"),
            models.CheckConstraint(
                condition=Q(handling_status__in=OrderHandlingStatus.values), name="valid_shop_order_handling",
            ),
            models.CheckConstraint(
                condition=Q(currency__in=ShopCurrency.values, quantity__gt=0, unit_price_sun__gt=0, total_sun__gt=0),
                name="valid_shop_order_amounts",
            ),
            models.CheckConstraint(
                condition=Q(status="paid", delivered_at__isnull=True)
                | Q(status="delivered", delivered_at__isnull=False),
                name="valid_shop_order_delivery",
            ),
            models.CheckConstraint(
                condition=Q(subscription_days=0, subscription_starts_at__isnull=True, subscription_expires_at__isnull=True)
                | Q(
                    subscription_days__range=(1, MAX_SUBSCRIPTION_DAYS), status="delivered",
                    subscription_starts_at__isnull=False, subscription_expires_at__isnull=False,
                    subscription_starts_at__gte=models.F("delivered_at"),
                    subscription_expires_at__gt=models.F("subscription_starts_at"),
                ),
                name="valid_shop_order_subscription",
            ),
        ]

    def __str__(self) -> str:
        return str(self.public_id)


class ShopSubscription(models.Model):
    """同一账户、同一套餐连续生效的起止时间，历史分段保存在订单上。"""

    account = models.ForeignKey(ShopAccount, on_delete=models.PROTECT, related_name="subscriptions")
    product = models.ForeignKey(ShopProduct, on_delete=models.PROTECT, related_name="subscriptions")
    starts_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    latest_order = models.OneToOneField(ShopOrder, on_delete=models.PROTECT, related_name="subscription")

    class Meta:
        ordering = ["-expires_at", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["account", "product"], name="unique_shop_subscription"),
            models.CheckConstraint(condition=Q(expires_at__gt=models.F("starts_at")), name="valid_shop_subscription"),
        ]


class ShopLedgerEntry(models.Model):
    class Kind(models.TextChoices):
        RECHARGE = "recharge", "充值入账"
        ORDER = "order", "订单扣账"

    account = models.ForeignKey(ShopAccount, on_delete=models.PROTECT, related_name="ledger_entries")
    kind = models.CharField(max_length=8, choices=Kind.choices)
    currency = models.CharField(max_length=4, choices=ShopCurrency.choices)
    amount_sun = models.BigIntegerField()
    reference = ExactCharField(max_length=160)
    order = models.OneToOneField(
        ShopOrder, on_delete=models.PROTECT, related_name="ledger_entry", null=True, blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["kind", "reference"], name="unique_shop_ledger_kind_reference",
            ),
            models.CheckConstraint(
                condition=Q(currency__in=ShopCurrency.values) & (
                    Q(kind="recharge", amount_sun__gt=0, order__isnull=True)
                    | Q(kind="order", amount_sun__lt=0, order__isnull=False)
                ),
                name="valid_shop_ledger_entry",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} #{self.pk}"
