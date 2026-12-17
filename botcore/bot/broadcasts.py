"""后台群发预览与提交。网络投递由私聊进程负责。"""

from hashlib import sha256
from uuid import UUID, uuid4

from django.contrib.auth import get_user_model
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from botcore.bot.transport import is_valid_update_id, telegram_bot_id_from_token
from botcore.models import BroadcastDelivery, TelegramBot, TelegramBotUser, TelegramBroadcast
from botcore.modules import module_enabled
from botcore.tron.persistence import reserve_sqlite_write

PREVIEW_TTL = 600
PREVIEW_SALT = "botcore.telegram.broadcast"
SNAPSHOT_BATCH_SIZE = 500


class BroadcastConflict(ValueError):
    """原预览已失效，不能沿用旧确认发送。"""


def audience(bot_id: int, identity: int) -> QuerySet[TelegramBotUser]:
    return TelegramBotUser.objects.filter(
        bot_id=bot_id, private_seen=True, private_telegram_bot_id=identity,
        user__is_active=True, user__is_bot=False, user__telegram_id__gt=0,
    ).exclude(user__telegram_id=identity)


def _require_ready(bot: TelegramBot) -> None:
    if not bot.enabled:
        raise BroadcastConflict("机器人已停用，请先启动机器人。")
    if not is_valid_update_id(bot.telegram_id) or telegram_bot_id_from_token(bot.resolve_token()) != bot.telegram_id:
        raise BroadcastConflict("请检查机器人令牌，等待轮询同步 Telegram 身份后再试。")


def _snapshot(bot: TelegramBot, job: TelegramBroadcast | None = None) -> tuple[int, str]:
    """预览和提交按相同顺序计算摘要。提交只遍历一次，摘要不符时整笔回滚。"""
    rows = audience(bot.pk, bot.telegram_id).order_by("pk").values_list("user__telegram_id", flat=True)
    digest = sha256()
    batch = []
    count = 0
    for chat_id in rows.iterator(chunk_size=SNAPSHOT_BATCH_SIZE):
        digest.update(chat_id.to_bytes(8, "big"))
        count += 1
        if job is not None:
            batch.append(BroadcastDelivery(broadcast=job, chat_id=chat_id))
            if len(batch) == SNAPSHOT_BATCH_SIZE:
                BroadcastDelivery.objects.bulk_create(batch)
                batch.clear()
    if batch:
        BroadcastDelivery.objects.bulk_create(batch)
    return count, digest.hexdigest()


def preview_broadcast(*, bot: int, text: str, operator_id: int) -> dict:
    owner = TelegramBot.objects.get(pk=bot)
    _require_ready(owner)
    total, digest = _snapshot(owner)
    confirmation = signing.dumps({
        "request": uuid4().hex, "operator": operator_id, "bot": bot, "identity": owner.telegram_id,
        "audience": digest, "text": sha256(text.encode()).hexdigest(),
    }, salt=PREVIEW_SALT)
    return {
        "bot": bot, "bot_name": owner.name, "telegram_bot_id": str(owner.telegram_id),
        "total": total, "text": text, "confirmation": confirmation if total else None,
    }


def _lock_operator(operator_id: int) -> None:
    reserve_sqlite_write(TelegramBroadcast.objects.filter(pk__isnull=True), "retry_at")
    if not get_user_model().objects.select_for_update().filter(
        pk=operator_id, is_active=True, is_staff=True, is_superuser=True,
    ).exists() or not module_enabled("broadcasts"):
        raise PermissionDenied("当前账号或模块已停用群发操作。")


@transaction.atomic
def enqueue_broadcast(*, bot: int, text: str, confirmation: str, operator_id: int) -> tuple[TelegramBroadcast, bool]:
    _lock_operator(operator_id)
    try:
        preview = signing.loads(confirmation, salt=PREVIEW_SALT)
    except signing.BadSignature:
        raise BroadcastConflict("无效的群发确认，请重新预览。") from None
    if (
        preview["operator"] != operator_id or preview["bot"] != bot
        or preview["text"] != sha256(text.encode()).hexdigest()
    ):
        raise BroadcastConflict("账号、机器人或消息内容已变更，请重新预览。")
    owner = TelegramBot.objects.select_for_update().get(pk=bot)
    request_id = UUID(preview["request"])
    # 首次提交可能已成功但浏览器没收到响应。过期后也允许用原凭证读取同一批次。
    existing = TelegramBroadcast.objects.filter(request_id=request_id).first()
    if existing:
        return existing, False
    try:
        signing.loads(confirmation, salt=PREVIEW_SALT, max_age=PREVIEW_TTL)
    except signing.SignatureExpired:
        raise BroadcastConflict("预览已超过 10 分钟，请重新预览。") from None
    _require_ready(owner)
    if preview["identity"] != owner.telegram_id:
        raise BroadcastConflict("机器人身份已变更，请重新预览。")
    job = TelegramBroadcast.objects.create(
        request_id=request_id, bot=owner, telegram_bot_id=owner.telegram_id, text=text,
    )
    total, digest = _snapshot(owner, job)
    if not total or digest != preview["audience"]:
        raise BroadcastConflict("接收名单已变化，请重新预览并确认人数。")
    return job, True


@transaction.atomic
def cancel_broadcast(*, request_id: UUID, bot: int, operator_id: int) -> TelegramBroadcast:
    _lock_operator(operator_id)
    job = TelegramBroadcast.objects.select_for_update().get(request_id=request_id, bot_id=bot)
    if not job.cancelled_at and job.deliveries.filter(
        status__in=[BroadcastDelivery.Status.PENDING, BroadcastDelivery.Status.SENDING],
    ).exists():
        job.cancelled_at = timezone.now()
        job.save(update_fields=["cancelled_at"])
        job.deliveries.filter(status=BroadcastDelivery.Status.PENDING).update(status=BroadcastDelivery.Status.CANCELLED)
    return job
