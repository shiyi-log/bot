"""生成 Telegram 私聊个人中心。"""

from typing import Any

from botcore.bot.transport import is_valid_update_id
from botcore.commerce.services import ShopOwner, format_sun, shop_summary
from botcore.models import TelegramBot, TronSubscription
from botcore.modules import module_enabled


def profile_text(bot: TelegramBot, telegram_bot_id: int, sender: dict[str, Any]) -> str:
    """展示当前用户和当前机器人 Telegram 身份下的监听统计。"""
    user_id = sender["id"]
    username = f"@{sender['username']}" if sender.get("username") else "未设置"
    bot_name = bot.name
    public_id = "暂未获取"
    subscription_count = "暂不可用"
    trx_balance = usdt_balance = order_count = "暂不可用"
    if is_valid_update_id(telegram_bot_id):
        public_id = str(telegram_bot_id)
        if module_enabled("tron"):
            subscription_count = str(TronSubscription.objects.filter(
                bot=bot, telegram_bot_id=telegram_bot_id, user__telegram_id=user_id,
            ).count())
        if module_enabled("commerce"):
            summary = shop_summary(ShopOwner(bot.pk, telegram_bot_id, user_id))
            trx_balance = format_sun(summary.trx_balance_sun)
            usdt_balance = format_sun(summary.usdt_balance_sun)
            order_count = str(summary.order_count)
        # 已保存资料可能仍属于更换令牌前的机器人。
        if bot.telegram_id == telegram_bot_id:
            bot_name = bot.telegram_name or bot_name
            if bot.username:
                bot_name = f"{bot_name}（@{bot.username}）"

    lines = [
        "个人中心",
        f"用户 ID：{user_id}",
        f"用户名：{username}",
        f"当前机器人：{bot_name}",
        f"Telegram 机器人 ID：{public_id}",
    ]
    if module_enabled("tron"):
        lines.append(f"已保存的监听地址：{subscription_count}")
    if module_enabled("commerce"):
        lines.extend([f"商城 TRX 余额：{trx_balance}", f"商城 USDT 余额：{usdt_balance}"])
    if module_enabled("orders"):
        lines.append(f"商城订单数：{order_count}")
    return "\n".join(lines)
