"""处理 Telegram 私聊中的一次性商品码与充值码兑换。"""

from botcore.bot.commerce_navigation import MISSING_IDENTITY, menu_reply, order_subscription_text
from botcore.commerce.cdk import CODE_PATTERN, CdkError, redeem_code
from botcore.commerce.services import ShopOwner, format_sun, shop_summary
from botcore.bot.transport import is_valid_update_id


def contains_cdk(message: dict) -> bool:
    """误贴的明文码也不能进入客服转发、草稿、备注或设备密钥。"""
    values = [message.get("text"), message.get("caption")]
    for field in ("entities", "caption_entities"):
        entities = message.get(field)
        if isinstance(entities, list):
            values.extend(item.get("url") for item in entities if isinstance(item, dict))
    return any(isinstance(value, str) and CODE_PATTERN.search(value) for value in values)


def cdk_command_reply(message, bot, telegram_bot_id: int):
    """只允许已确认的本人私聊提交一个 CDK。"""
    user_id = message.private_user_id
    if user_id is None:
        return menu_reply(message.chat_id, "请在机器人私聊中兑换 CDK。")
    if not is_valid_update_id(telegram_bot_id):
        return menu_reply(user_id, MISSING_IDENTITY)
    parts = message.text.split(maxsplit=1)
    if len(parts) != 2:
        return menu_reply(user_id, "请发送 /cdk 和完整兑换码。")
    try:
        redemption, created = redeem_code(ShopOwner(bot.pk, telegram_bot_id, user_id), parts[1], return_created=True)
    except CdkError as error:
        return menu_reply(user_id, str(error))

    if redemption.product_order_id is not None:
        order = redemption.product_order
        if not created:
            return menu_reply(
                user_id, f"商品码已兑换，本次未重复下单\n订单号：{order.public_id.hex}",
            )
        text = f"商品码兑换成功\n订单号：{order.public_id.hex}\n商品：{order.product_name}"
        if order.subscription_days:
            text += f"\n\n{order_subscription_text(order)}"
        else:
            text += f"\n数量：{order.quantity}\n领取方式：商品码"
        return menu_reply(user_id, text)

    entry = redemption.credit_entry
    summary = shop_summary(ShopOwner(bot.pk, telegram_bot_id, user_id))
    balance = summary.trx_balance_sun if entry.currency == "TRX" else summary.usdt_balance_sun
    if not created:
        return menu_reply(
            user_id,
            f"充值码已兑换，本次未重复入账\n当前余额：{format_sun(balance)} {entry.currency}",
        )
    return menu_reply(
        user_id,
        f"充值码兑换成功\n已增加：+{format_sun(entry.amount_sun)} {entry.currency}\n"
        f"当前余额：{format_sun(balance)} {entry.currency}",
    )
