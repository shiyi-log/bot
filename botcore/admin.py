from django import forms
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction

from botcore.api.module_middleware import disabled_bot_fields
from botcore.backoffice_admin import ModuleModelAdmin
from botcore.bot.admin_operations import lock_button_bots
from botcore.commerce.admin import ReadOnlyAdmin
from botcore.tron.persistence import reserve_sqlite_write
from botcore.tron.subscriptions import delete_managed_addresses, update_managed_address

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

admin.site.register([TelegramBotUser, TelegramGroup, TelegramGroupMember], ModuleModelAdmin, module_key="directory")
admin.site.register(BotSettings, ModuleModelAdmin, module_key="settings")


@admin.register(TelegramBot)
class TelegramBotAdmin(ModuleModelAdmin):
    # 轮询和投递关闭时仍允许编辑机器人，欢迎和克隆字段分别校验。
    module_key = None

    def get_exclude(self, request, obj=None):
        return tuple(disabled_bot_fields(request))

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        if request.method == "POST" and not disabled_bot_fields(request).isdisjoint(request.POST):
            raise PermissionDenied("提交内容包含已关闭模块的机器人设置。")
        return super().changeform_view(request, object_id, form_url, extra_context)


class ButtonParentField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.bot.name} #{obj.bot_id} · {obj.get_placement_display()} · {obj.text} #{obj.pk}"


class TelegramBotButtonForm(forms.ModelForm):
    parent = ButtonParentField(
        label="上级键盘或按钮", empty_label="/start", required=False,
        queryset=TelegramBotButton.parent_choices().select_related("bot"),
    )

    class Meta:
        model = TelegramBotButton
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk and "parent" in self.fields:
            field = self.fields["parent"]
            field.queryset = field.queryset.filter(bot_id=self.instance.bot_id).exclude(pk=self.instance.pk)

    def clean(self):
        data = super().clean()
        if "bot" in data and connection.in_atomic_block:
            # Django 在提交表单时已开启事务，先锁住双方，再由模型校验完整层级。
            ids = {data["bot"].pk}
            if self.instance.pk:
                ids.add(self.instance.bot_id)
            if lock_button_bots(*ids) != ids:
                raise forms.ValidationError("机器人已删除，请刷新后重试。")
        return data


@admin.register(TelegramBotButton)
class TelegramBotButtonAdmin(ModuleModelAdmin):
    module_key = "buttons"
    form = TelegramBotButtonForm
    list_display = ("text", "bot", "parent_label", "placement", "row", "position", "enabled")
    list_select_related = ("bot", "parent")

    @admin.display(description="上级键盘或按钮")
    def parent_label(self, obj):
        return obj.parent_text

    @transaction.atomic
    def changelist_view(self, request, extra_context=None):
        # 让批量删除的关系检查与删除本身也在同一事务中。
        return super().changelist_view(request, extra_context)

    def get_deleted_objects(self, objs, request):
        if request.method == "POST":
            lock_button_bots(*(obj.bot_id for obj in objs))
        deleted, counts, permissions, protected = super().get_deleted_objects(objs, request)
        # 即便批量选中了父、子，也需先处理子按钮。整台机器人删除仍由 Django 收集级联关系。
        if not protected and TelegramBotButton.objects.filter(parent_id__in=[obj.pk for obj in objs]).exists():
            protected.append("请先移走或删除子按钮，再删除该按钮。")
        return deleted, counts, permissions, protected


@admin.register(TelegramUser)
class TelegramUserAdmin(ModuleModelAdmin):
    module_key = "directory"

    def get_readonly_fields(self, request, obj=None):
        # 已采集的 Telegram ID 同时标识商城账户归属，后台只允许编辑公开资料。
        return ("telegram_id",) if obj is not None else ()


@admin.register(TronAlert, TronBlockCursor)
class LegacyTronArchiveAdmin(ReadOnlyAdmin):
    """旧数据库行仅用于查阅和导入。"""

    module_key = "tron"


@admin.register(TronTransferEvent)
class TronTransferEventAdmin(ReadOnlyAdmin):
    module_key = "tron"
    search_fields = ("=tx_id", "=from_address", "=to_address")
    list_display = ("tx_id", "event_index", "currency", "amount_sun", "block_number")


@admin.register(TronAddress)
class TronAddressAdmin(ModuleModelAdmin):
    module_key = "tron"
    readonly_fields = (
        "balance_sun", "usdt_balance_sun", "resource_snapshot", "resource_sampled_at",
        "permission_snapshot", "last_transaction_id", "status", "last_error", "last_checked_at",
    )

    def save_model(self, request, obj, form, change):
        if not change:
            return super().save_model(request, obj, form, change)
        values = {
            field: getattr(obj, field)
            for field in ("address", "label", "enabled") if field in form.changed_data
        }
        if values:
            update_managed_address(obj, values)
        obj.refresh_from_db()

    def delete_view(self, request, object_id, extra_context=None):
        if request.method != "POST" or connection.vendor != "sqlite":
            return super().delete_view(request, object_id, extra_context)
        with transaction.atomic():
            # SQLite 的写锁作用于整个库。先取得写锁，再让后台读取级联关系和写日志。
            reserve_sqlite_write(TronAddress.objects.filter(pk__isnull=True), "enabled")
            return super().delete_view(request, object_id, extra_context)

    def get_deleted_objects(self, objs, request):
        if connection.vendor == "mysql" and request.method == "POST" and connection.in_atomic_block:
            # Django 在单条删除事务内先预览关联记录。先锁地址，防止新订阅逃过该预览。
            addresses = self.get_queryset(request).filter(pk__in=[obj.pk for obj in objs])
            list(addresses.order_by("pk").select_for_update().values_list("pk", flat=True))
        return super().get_deleted_objects(objs, request)

    def delete_model(self, request, obj):
        delete_managed_addresses(self.get_queryset(request).filter(pk=obj.pk))

    def delete_queryset(self, request, queryset):
        delete_managed_addresses(queryset)
