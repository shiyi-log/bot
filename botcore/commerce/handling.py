"""单独维护商城订单和充值单的人工处理进度。"""

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import QuerySet

from botcore.api.operator_access import backoffice_user_capabilities
from botcore.commerce.models import ShopAccount, ShopOrder
from botcore.commerce.recharges import ShopRechargeRequest
from botcore.tron.persistence import reserve_sqlite_write


MAX_HANDLING_VERSION = 2**31 - 1
HANDLING_CAPABILITIES = {
    ShopOrder: "commerce.orders.handle",
    ShopRechargeRequest: "commerce.recharges.handle",
}


class HandlingConflict(ValueError):
    """订单的人工处理进度已变化。"""


@transaction.atomic
def set_order_handling(
    orders: QuerySet, *, bot: int, handling_status: str, handling_version: int,
    operator_id: int | None, local_access: bool,
) -> ShopOrder | ShopRechargeRequest:
    reserve_sqlite_write(orders.filter(pk__isnull=True), "handling_version")
    if not local_access:
        # 请求鉴权与提交之间可能撤销角色，锁住当前账号和角色成员关系至提交。
        operator = get_user_model().objects.select_for_update().filter(pk=operator_id).first()
        if operator is None or HANDLING_CAPABILITIES[orders.model] not in backoffice_user_capabilities(operator, lock=True):
            raise PermissionDenied("当前账号无权修改该订单的人工处理状态。")

    accounts = ShopAccount.objects.filter(bot_id=bot).values("pk")
    order = orders.select_for_update().get(account_id__in=accounts)
    # 响应丢失后允许重放，不能由过期页面把新进度改回旧状态。
    if order.handling_status == handling_status and handling_version <= order.handling_version:
        return order
    if order.handling_version != handling_version:
        raise HandlingConflict("人工处理状态已更新，请刷新后重试。")
    if handling_version >= MAX_HANDLING_VERSION:
        raise HandlingConflict("人工处理版本已达到上限。")
    order.handling_status = handling_status
    order.handling_version += 1
    order.save(update_fields=["handling_status", "handling_version"])
    return order
