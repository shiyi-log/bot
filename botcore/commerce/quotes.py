"""保存 Telegram 用户确认下单时看到的报价。"""

from uuid import uuid4

from django.db import models


class ShopQuote(models.Model):
    public_id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    button = models.ForeignKey("botcore.TelegramBotButton", on_delete=models.CASCADE)
    telegram_bot_id = models.PositiveBigIntegerField()
    user = models.ForeignKey("botcore.TelegramUser", on_delete=models.CASCADE)
    product = models.ForeignKey("botcore.ShopProduct", on_delete=models.CASCADE)
    product_name = models.CharField(max_length=128)
    quantity = models.PositiveSmallIntegerField()
    currency = models.CharField(max_length=4)
    price_sun = models.PositiveBigIntegerField()
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(telegram_bot_id__gt=0, quantity__gt=0, currency__in=("TRX", "USDT"), price_sun__gt=0),
                name="valid_shop_quote_terms",
            ),
        ]
