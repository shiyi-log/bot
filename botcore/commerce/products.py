"""商城商品的幂等创建与库存快照校验。"""

import json
from hashlib import sha256
from uuid import UUID

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from botcore.commerce.models import DEFAULT_PRODUCT_SORT_ORDER, ShopProduct
from botcore.models import TelegramBot
from botcore.tron.persistence import reserve_sqlite_write


class ProductConflict(ValueError):
    """商品创建请求已被使用，或编辑时的商品快照已过期。"""


def _digest(data) -> str:
    return sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def product_version(product: ShopProduct) -> str:
    return _digest(product.edit_snapshot())


@transaction.atomic
def save_product(
    *, bot: int, operator_id: int | None, local_access: bool,
    product_id: int | None = None, request_id: UUID | None = None, version: str | None = None, **changes,
) -> tuple[ShopProduct, bool]:
    if not changes or changes.keys() - {
        "name", "description", "currency", "price_sun", "stock", "sort_order", "subscription_days", "enabled",
    }:
        raise ValidationError({"detail": "请只提交可编辑的商品字段。"})
    reserve_sqlite_write(ShopProduct.objects.filter(pk__isnull=True), "stock")
    if not local_access and not get_user_model().objects.select_for_update().filter(
        pk=operator_id, is_active=True, is_staff=True, is_superuser=True,
    ).exists():
        raise PermissionDenied("当前账号无权管理商品。")
    owner = TelegramBot.objects.select_for_update().only("name").get(pk=bot)
    products = ShopProduct.objects.select_for_update()
    if product_id is None:
        if request_id is None:
            raise ValidationError({"request_id": "请提交创建请求编号。"})
        # 对比初次创建的内容，后续编辑或售出库存不会导致同一请求重复上架。
        # 默认排序沿用旧请求的摘要，升级前创建的商品也能安全重放。
        if changes.get("sort_order") == DEFAULT_PRODUCT_SORT_ORDER:
            del changes["sort_order"]
        digest = _digest({"bot": bot, **changes})
        product, created = products.get_or_create(
            create_request_id=request_id, defaults={"bot": owner, "create_request_digest": digest, **changes},
        )
        if product.bot_id != bot or product.create_request_digest != digest:
            raise ProductConflict("该请求编号已用于其他商品内容，请刷新后核对。")
    else:
        product = products.get(pk=product_id, bot_id=bot)
        if version != product_version(product):
            raise ProductConflict("商品资料或库存已变化，请刷新后重新编辑。")
        if "subscription_days" in changes:
            product.validate_subscription_days_change(changes["subscription_days"])
        for field, value in changes.items():
            setattr(product, field, value)
        product.save(update_fields=changes.keys())
        created = False
    product.bot = owner
    return product, created
