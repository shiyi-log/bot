"""从持久 Redis 独立投递 Bark，不占用 Telegram 的租约或重试次数。"""

from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import uuid4

from django.utils import timezone

from botcore.bot.tron_notification_delivery import active_parts, notification_source
from botcore.bot.tron_notification_messages import notification_message
from botcore.models import TronSubscription
from botcore.services.bark import send_bark
from botcore.services.bark_delivery import (
    BATCH_SIZE, LEASE_TIME, MAX_ATTEMPTS, RETRY_DELAYS, active_bindings, deliver,
)
from botcore.tron.notification_events import FREEZE_ALERT_TYPES
from botcore.tron.redis_store import TronRedisStore, TronRedisTransaction, get_tron_store


_COLLECTION = "bark_notifications"


def _reserve(txn: TronRedisTransaction, pk: int, lease: str):
    task = txn.get(_COLLECTION, pk)
    now = timezone.now()
    if (
        not task or task["status"] != "pending" or datetime.fromisoformat(task["next_attempt_at"]) > now
        or (task.get("lease_until") and datetime.fromisoformat(task["lease_until"]) > now)
    ):
        return "skipped"
    if task["attempts"] >= MAX_ATTEMPTS:
        txn.delete(_COLLECTION, pk)
        return "failed"
    record = txn.get("notifications", pk)
    if not record or record["id"] != pk:
        txn.delete(_COLLECTION, pk)
        return "cancelled"
    observed = datetime.fromisoformat(record["observed_at"])
    subscription = TronSubscription.objects.select_related("address", "user", "bot").filter(
        pk=record["subscription_id"],
    ).first()
    if (
        subscription is None or not active_parts(record, subscription)
        or observed < now - timedelta(days=1)
    ):
        txn.delete(_COLLECTION, pk)
        return "cancelled"
    binding = active_bindings().filter(
        bot_id=subscription.bot_id, telegram_bot_id=subscription.telegram_bot_id,
        user_id=subscription.user_id, version=task["version"], enabled_since__lt=observed,
    ).first()
    if binding is None:
        txn.delete(_COLLECTION, pk)
        return "cancelled"
    # 密钥只在当前进程内解密。来源、租约和重试状态均不保存设备信息。
    source = notification_source(txn, record, subscription)
    subscription.remark = ""
    message = notification_message(record, subscription, source)
    if message is None:
        txn.delete(_COLLECTION, pk)
        return "cancelled"
    text = message.text
    if record.get("alert_type") in FREEZE_ALERT_TYPES:
        # Bark 不支持 Telegram 按钮，只附上当前提案或执行交易的已核验链接。
        text += "\n\n" + message.detail_url
    task.update(lease_id=lease, lease_until=(now + LEASE_TIME).isoformat(), attempts=task["attempts"] + 1)
    txn.put(_COLLECTION, pk, task)
    return binding, text, task["attempts"]


def _finish(txn: TronRedisTransaction, pk: int, lease: str, outcome: str) -> str:
    task = txn.get(_COLLECTION, pk)
    if not task or task["lease_id"] != lease:
        return "skipped"
    if outcome == "retried":
        due = timezone.now() + timedelta(seconds=RETRY_DELAYS[task["attempts"] - 1])
        task.update(lease_id=None, lease_until=None, next_attempt_at=due.isoformat())
        txn.put(_COLLECTION, pk, task)
    elif outcome == "skipped":
        # 关闭发生在领取后、真实请求前时归还本次预扣次数并保留任务正文。
        task["attempts"] = max(task["attempts"] - 1, 0)
        task.update(lease_id=None, lease_until=None, next_attempt_at=timezone.now().isoformat())
        txn.put(_COLLECTION, pk, task)
    else:
        # 原始通知去重索引仍然存在，同一来源无法重新入队。
        txn.delete(_COLLECTION, pk)
    return outcome


def _compact(text: str) -> tuple[str, str]:
    title, _, body = text.partition("\n")
    body = body.strip() or "监听地址有新的变动。"
    # 给通知载荷留出字段和转义开销，不截断 UTF-8 字符。
    if len(body.encode()) > 2300:
        body = body.encode()[:2200].decode(errors="ignore").rstrip() + "\n\n更多详情请查看 Telegram。"
    return title, body


def deliver_monitor_batch(
    *, stopping: Callable[[], bool], store: TronRedisStore | None = None, send: Callable = send_bark,
) -> dict[str, int]:
    store = store if store is not None else get_tron_store()
    results = dict.fromkeys(("sent", "failed", "retried", "cancelled", "skipped"), 0)
    for pk in store.due_bark_notifications(timezone.now(), BATCH_SIZE):
        if stopping():
            break
        lease = uuid4().hex
        reserved = store.atomic(lambda txn: _reserve(txn, pk, lease))
        if isinstance(reserved, str):
            results[reserved] += 1
            continue
        binding, text, attempts = reserved
        title, body = _compact(text)
        outcome = deliver(binding, title=title, body=body, group="TRON 监控", attempts=attempts, send=send)
        results[store.atomic(lambda txn: _finish(txn, pk, lease, outcome))] += 1
    return results
