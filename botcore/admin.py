from django.contrib import admin
from django.db import connection, transaction

from botcore.commerce.admin import ReadOnlyAdmin
from botcore.tron.persistence import reserve_sqlite_write
from botcore.tron.subscriptions import delete_managed_addresses

from .models import (
    BotSettings,
    TelegramBot,
    TelegramBotButton,
    TelegramBotUser,
    TelegramGroup,
    TelegramGroupMember,
    TelegramUser,
    TronAddress,
    TronAlert,
    TronBlockCursor,
    TronTransferEvent,
)

admin.site.register([
    TelegramBot,
    TelegramBotButton,
    TelegramBotUser,
    TelegramUser,
    TelegramGroup,
    TelegramGroupMember,
    BotSettings,
    TronAlert,
    TronBlockCursor,
])


@admin.register(TronTransferEvent)
class TronTransferEventAdmin(ReadOnlyAdmin):
    search_fields = ("=tx_id", "=from_address", "=to_address")
    list_display = ("tx_id", "event_index", "currency", "amount_sun", "block_number")


@admin.register(TronAddress)
class TronAddressAdmin(admin.ModelAdmin):
    def delete_view(self, request, object_id, extra_context=None):
        if request.method != "POST" or connection.vendor != "sqlite":
            return super().delete_view(request, object_id, extra_context)
        with transaction.atomic():
            # SQLite 的写锁作用于整个库。先取得写锁，再让后台读取级联关系和写日志。
            reserve_sqlite_write(TronAddress.objects.filter(pk__isnull=True), "enabled")
            return super().delete_view(request, object_id, extra_context)

    def delete_model(self, request, obj):
        delete_managed_addresses(self.get_queryset(request).filter(pk=obj.pk))

    def delete_queryset(self, request, queryset):
        delete_managed_addresses(queryset)
