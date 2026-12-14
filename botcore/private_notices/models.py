"""Telegram 官方私聊授权、用户选择的通知渠道和短期投递队列。"""

from uuid import uuid4

from django.db import models
from django.utils import timezone


class PrivateConnection(models.Model):
    # 用户可能先连接秘书机器人，之后才首次向它发送 /notify。
    bot = models.ForeignKey("botcore.TelegramBot", on_delete=models.CASCADE)
    telegram_bot_id = models.PositiveBigIntegerField()
    owner_id = models.PositiveBigIntegerField()
    connection_hash = models.CharField(max_length=64)
    active = models.BooleanField(default=False)
    last_update_id = models.PositiveBigIntegerField(default=0)
    updated_at = models.DateTimeField(default=timezone.now)
    revision = models.UUIDField(default=uuid4, editable=False)
    include_words = models.TextField(blank=True, editable=False)
    exclude_words = models.TextField(blank=True, editable=False)
    quiet_start = models.PositiveSmallIntegerField(null=True)
    quiet_end = models.PositiveSmallIntegerField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["bot", "telegram_bot_id", "owner_id"], name="pn_owner"),
            models.UniqueConstraint(fields=["bot", "telegram_bot_id", "connection_hash"], name="pn_connection"),
        ]


class NoticeChannel(models.Model):
    class Channel(models.TextChoices):
        BARK = "bark", "Bark"
        PUSHPLUS = "pushplus", "PushPlus"
        EMAIL = "email", "邮件"
        WEBHOOK = "webhook", "Webhook"

    class Mode(models.TextChoices):
        PRIVATE = "private", "隐私"
        SUMMARY = "summary", "摘要"
        FULL = "full", "正文"

    connection = models.ForeignKey(PrivateConnection, on_delete=models.CASCADE, related_name="channels")
    channel = models.CharField(max_length=12, choices=Channel.choices)
    target = models.TextField(editable=False)
    revision = models.UUIDField(default=uuid4, editable=False)
    enabled = models.BooleanField(default=False)
    enabled_at = models.DateTimeField(null=True)
    mode = models.CharField(max_length=12, choices=Mode.choices, default=Mode.PRIVATE)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["connection", "channel"], name="pn_one_target_per_channel"),
        ]


class PrivateDelivery(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "待发送"
        SENT = "sent", "已受理"
        FAILED = "failed", "失败"
        CANCELLED = "cancelled", "已取消"

    route = models.ForeignKey(NoticeChannel, on_delete=models.CASCADE, related_name="deliveries")
    revision = models.UUIDField()
    event_id = models.UUIDField(default=uuid4, unique=True, editable=False)
    message_hash = models.CharField(max_length=64, null=True)
    is_test = models.BooleanField(default=False)
    body = models.TextField(editable=False, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    error_code = models.CharField(max_length=64, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    lease_id = models.UUIDField(null=True)
    lease_until = models.DateTimeField(null=True)
    created_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True)

    class Meta:
        indexes = [
            models.Index(fields=["status", "next_attempt_at"], name="pn_due"),
            models.Index(fields=["finished_at"], name="pn_finished"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["route", "message_hash"], name="pn_once_per_route"),
        ]


class NoticePreference(models.Model):
    """每台机器人下每位用户独立选择通知，不要求先连接秘书机器人。"""

    bot = models.ForeignKey("botcore.TelegramBot", on_delete=models.CASCADE)
    telegram_bot_id = models.PositiveBigIntegerField()
    owner_id = models.PositiveBigIntegerField()
    # 缺省沿用原订阅，关闭时为 off，重新开启时为生效时间。
    rules = models.JSONField(default=dict)
    revision = models.UUIDField(default=uuid4, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["bot", "telegram_bot_id", "owner_id"], name="pn_preference_owner"),
        ]
