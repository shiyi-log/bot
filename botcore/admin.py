from django.contrib import admin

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
    TronTransferEvent,
])


@admin.register(TronAddress)
class TronAddressAdmin(admin.ModelAdmin):
    def delete_model(self, request, obj):
        delete_managed_addresses(self.get_queryset(request).filter(pk=obj.pk))

    def delete_queryset(self, request, queryset):
        delete_managed_addresses(queryset)
