"""商城商品的幂等创建与库存快照校验。"""

import json
from hashlib import sha256
from uuid import UUID

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from botcore.commerce.models import DEFAULT_PRODUCT_SORT_ORDER, MAX_PRODUCT_ROW, ShopProduct
from botcore.models import TelegramBot
from botcore.tron.persistence import reserve_sqlite_write


class ProductConflict(ValueError):
    """商品创建请求已被使用，或编辑时的商品快照已过期。"""


def _digest(data) -> str:
    return sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def product_version(product: ShopProduct) -> str:
    return _digest(product.edit_snapshot())


def _resolve_slot(owner: TelegramBot, changes: dict, product: ShopProduct | None = None) -> None:
    # 旧客户端的排序从 0 起算，新行号从 1 起算。普通资料修改不移动商品。
    if "sort_order" in changes:
        if "row" in changes or "position" in changes:
            raise ValidationError({"sort_order": "请使用行号和列号，不要同时提交旧排序值。"})
        if not product or changes["sort_order"] != product.sort_order:
            changes["row"] = min(changes["sort_order"] + 1, MAX_PRODUCT_ROW)
            changes["position"] = 1
    if "row" not in changes and "position" not in changes:
        if product is None:
            changes["row"], changes["position"] = ShopProduct.next_slot(owner.pk)
        return
    if product is not None:
        row = changes.get("row", product.row)
        position = changes.get("position", product.position)
    else:
        if "row" not in changes or "position" not in changes:
            raise ValidationError({"position": "请同时填写商品行号和列号。"})
        row, position = changes["row"], changes["position"]
    occupied = ShopProduct.objects.filter(bot=owner, row=row, position=position)
    if product:
        occupied = occupied.exclude(pk=product.pk)
    if occupied.exists():
        raise ValidationError({"position": f"第 {row} 行第 {position} 列已被占用，请选择其他位置。"})


@transaction.atomic
def save_product(
    *, bot: int, operator_id: int | None, local_access: bool,
    product_id: int | None = None, request_id: UUID | None = None, version: str | None = None, **changes,
) -> tuple[ShopProduct, bool]:
    if not changes or changes.keys() - {
        "name", "description", "currency", "price_sun", "stock", "sort_order", "row", "position",
        "subscription_days", "cdk_enabled", "enabled",
    }:
        raise ValidationError({"detail": "请只提交可编辑的商品字段。"})
    reserve_sqlite_write(ShopProduct.objects.filter(pk__isnull=True), "stock")
    if not local_access and not get_user_model().objects.select_for_update().filter(
        pk=operator_id, is_active=True, is_staff=True, is_superuser=True,
    ).exists():
        raise PermissionDenied("当前账号无权管理商品。")
    owner = TelegramBot.objects.select_for_update().only("name", "telegram_id").get(pk=bot)
    products = ShopProduct.objects.select_for_update()
    if product_id is None:
        if request_id is None:
            raise ValidationError({"request_id": "请提交创建请求编号。"})
        # 先核对重放，再检查位置。重试时原商品可能已经移动或原位置已另作他用。
        if changes.get("sort_order") == DEFAULT_PRODUCT_SORT_ORDER and not ({"row", "position"} & changes.keys()):
            del changes["sort_order"]
        # 关闭商品码等同于旧版未提供该字段，只有显式开启才改变创建请求摘要。
        if changes.get("cdk_enabled") is False:
            del changes["cdk_enabled"]
        digest = _digest({"bot": bot, **changes})
        product = products.filter(create_request_id=request_id).first()
        if product is None:
            _resolve_slot(owner, changes)
            product, created = products.get_or_create(
                create_request_id=request_id, defaults={"bot": owner, "create_request_digest": digest, **changes},
            )
        else:
            created = False
        if product.bot_id != bot or product.create_request_digest != digest:
            raise ProductConflict("该请求编号已用于其他商品内容，请刷新后核对。")
    else:
        product = products.get(pk=product_id, bot_id=bot)
        if version != product_version(product):
            raise ProductConflict("商品资料或库存已变化，请刷新后重新编辑。")
        if "subscription_days" in changes:
            product.validate_subscription_days_change(changes["subscription_days"])
        _resolve_slot(owner, changes, product)
        for field, value in changes.items():
            setattr(product, field, value)
        product.save(update_fields=changes.keys())
        created = False
    product.bot = owner
    return product, created
