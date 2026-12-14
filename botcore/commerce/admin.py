"""在 Django 后台管理商城，以及按专用权限审核到账申请。"""

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.utils import unquote
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.http import HttpResponseBadRequest, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.html import format_html

from botcore.api.operator_access import can_review_commerce
from botcore.commerce.models import ShopAccount, ShopLedgerEntry, ShopOrder, ShopProduct
from botcore.commerce.recharges import (
    MAX_EVENT_INDEX,
    RechargeError,
    ShopReceivingAddress,
    ShopRechargeRequest,
    confirm_recharge,
    recharge_receipt_options,
    reject_recharge,
)
from botcore.commerce.services import ShopError, format_sun, mark_order_delivered
from botcore.tron.persistence import reserve_sqlite_write


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ShopAdmin(admin.ModelAdmin):
    def has_module_permission(self, request):
        return request.user.is_superuser and super().has_module_permission(request)

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser and super().has_view_permission(request, obj)

    def has_add_permission(self, request):
        return request.user.is_superuser and super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False


class ShopReadOnlyAdmin(ReadOnlyAdmin, ShopAdmin):
    pass


class ProductAdminForm(forms.ModelForm):
    edit_snapshot = forms.CharField(widget=forms.HiddenInput, required=False)

    class Meta:
        model = ShopProduct
        fields = "__all__"
        help_texts = {
            "price_sun": "按最小单位填写。1 TRX 或 1 USDT 对应 1,000,000 个最小单位。",
            "stock": "填写当前库存数量，留空表示不限。",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        product = self.instance
        self.snapshot = [product.pk, product.name, product.description, product.currency,
                         product.price_sun, product.stock, product.enabled]
        if product.pk and not self.is_bound:
            self.initial["edit_snapshot"] = signing.dumps(self.snapshot, salt="botcore.shop.product")

    def clean(self):
        cleaned = super().clean()
        if not self.instance.pk:
            return cleaned
        try:
            submitted = signing.loads(cleaned.get("edit_snapshot", ""), salt="botcore.shop.product")
        except signing.BadSignature:
            submitted = None
        if submitted != self.snapshot:
            raise forms.ValidationError("商品资料或库存已变化，请刷新页面后重新编辑。")
        return cleaned


@admin.register(ShopProduct)
class ShopProductAdmin(ShopAdmin):
    form = ProductAdminForm
    list_display = ("name", "bot", "currency", "price_sun", "stock", "enabled")
    list_filter = ("bot", "currency", "enabled")
    search_fields = ("name",)

    def get_readonly_fields(self, request, obj=None):
        return ("bot",) if obj is not None else ()

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        if request.method != "POST" or object_id is None or not self.has_change_permission(request):
            return super().changeform_view(request, object_id, form_url, extra_context)
        with transaction.atomic():
            # 保存前的快照比较和写入需要一起持锁，避免下单扣库存后被旧表单覆盖。
            if connection.vendor == "sqlite":
                reserve_sqlite_write(ShopProduct.objects.filter(pk__isnull=True), "stock")
            else:
                product = self.get_object(request, unquote(object_id))
                if product is not None:
                    ShopProduct.objects.select_for_update().filter(pk=product.pk).exists()
            return super().changeform_view(request, object_id, form_url, extra_context)


@admin.register(ShopAccount)
class ShopAccountAdmin(ShopReadOnlyAdmin):
    list_display = ("id", "bot", "telegram_bot_id", "user", "trx_balance_sun", "usdt_balance_sun")
    list_select_related = ("bot", "user")
    search_fields = ("=user__telegram_id", "user__username")


@admin.register(ShopLedgerEntry)
class ShopLedgerEntryAdmin(ShopReadOnlyAdmin):
    list_display = ("created_at", "account", "kind", "currency", "amount_sun", "reference")
    list_filter = ("kind", "currency")
    list_select_related = ("account__bot", "account__user")
    search_fields = ("=account__user__telegram_id", "=reference")


@admin.register(ShopOrder)
class ShopOrderAdmin(ShopReadOnlyAdmin):
    list_display = ("public_id", "account", "product_name", "quantity", "total_sun", "currency", "status", "created_at")
    list_filter = ("status", "currency")
    list_select_related = ("account__bot", "account__user")
    search_fields = ("=public_id", "=account__user__telegram_id", "product_name")
    actions = ("mark_delivered",)

    def has_deliver_permission(self, request):
        return self.has_view_permission(request)

    @admin.action(description="将所选已支付订单标记为已交付", permissions=["deliver"])
    def mark_delivered(self, request, queryset):
        for order in queryset:
            try:
                mark_order_delivered(bot_id=order.account.bot_id, public_id=order.public_id)
            except ShopError as exc:
                self.message_user(request, f"订单 {order.public_id}：{exc}", messages.ERROR)
            else:
                self.message_user(request, f"订单 {order.public_id} 已标记交付。", messages.SUCCESS)


class ReceivingAddressForm(forms.ModelForm):
    class Meta:
        model = ShopReceivingAddress
        fields = "__all__"
        help_texts = {"address": "启用后，TRON 扫块器将匹配发往此地址的商城入账。"}

    def clean(self):
        cleaned = super().clean()
        bot = cleaned.get("bot", getattr(self.instance, "bot", None))
        telegram_bot_id = cleaned.get("telegram_bot_id", self.instance.telegram_bot_id)
        if cleaned.get("enabled") and bot is not None and bot.telegram_id != telegram_bot_id:
            self.add_error(None, "Telegram 机器人 ID 必须与所选机器人的当前 ID 一致。")
        return cleaned


@admin.register(ShopReceivingAddress)
class ShopReceivingAddressAdmin(ShopAdmin):
    form = ReceivingAddressForm
    list_display = ("address", "bot", "telegram_bot_id", "enabled")
    list_filter = ("bot", "enabled")
    search_fields = ("=address",)

    def get_readonly_fields(self, request, obj=None):
        return ("bot", "telegram_bot_id") if obj is not None else ()


class RechargeApprovalForm(forms.Form):
    event_index = forms.TypedChoiceField(label="扫块转账记录", coerce=int)
    verified = forms.BooleanField(label="我已核验链上实际到账及申请人归属")

    def __init__(self, *args, recharge, **kwargs):
        super().__init__(*args, **kwargs)
        try:
            events, historical_lookup = recharge_receipt_options(recharge)
        except RechargeError as error:
            self.storage_error = str(error)
            self.has_events = False
            self.historical_lookup = False
            return
        self.storage_error = None
        self.historical_lookup = historical_lookup
        if historical_lookup:
            self.fields["event_index"] = forms.IntegerField(
                label="历史合约索引", min_value=0, max_value=MAX_EVENT_INDEX,
                help_text="旧扫块记录按原合约索引查询，请填写已核验的交易合约索引。",
            )
        choices = [
            (
                event.event_index,
                f"索引 {event.event_index}，区块 {event.block_number}，"
                f"{format_sun(event.amount_sun)} {event.currency}，"
                f"{event.from_address} → {event.to_address}",
            )
            for event in events
        ]
        if not historical_lookup:
            self.fields["event_index"].choices = [("", "请选择已核验的事件"), *choices]
        self.has_events = historical_lookup or bool(choices)


@admin.register(ShopRechargeRequest)
class ShopRechargeRequestAdmin(ShopReadOnlyAdmin):
    list_display = ("order_number", "account", "tx_id", "display_status", "currency", "amount_sun", "created_at", "review_link")
    list_filter = ("status", "currency")
    list_select_related = ("account__bot", "account__user")
    search_fields = ("=order_number", "=tx_id", "=account__user__telegram_id")
    readonly_fields = ("review_link",)

    def has_module_permission(self, request):
        return can_review_commerce(request.user)

    def has_view_permission(self, request, obj=None):
        return can_review_commerce(request.user)

    @admin.display(description="审核")
    def review_link(self, obj):
        if obj.is_automatic or obj.status != ShopRechargeRequest.Status.PENDING:
            return "—"
        url = reverse("admin:botcore_shoprechargerequest_review", args=[obj.pk])
        return format_html('<a href="{}">审核到账申请</a>', url)

    def get_urls(self):
        return [
            path(
                "<int:object_id>/review/", self.admin_site.admin_view(self.review),
                name="botcore_shoprechargerequest_review",
            ),
            *super().get_urls(),
        ]

    def review(self, request, object_id):
        if not self.has_view_permission(request):
            raise PermissionDenied
        if request.method not in {"GET", "POST"}:
            return HttpResponseNotAllowed(["GET", "POST"])
        recharge = get_object_or_404(self.get_queryset(request).select_related("account__user"), pk=object_id)
        change_url = reverse("admin:botcore_shoprechargerequest_change", args=[object_id])
        if recharge.is_automatic or recharge.status != ShopRechargeRequest.Status.PENDING:
            return redirect(change_url)

        decision = request.POST.get("decision")
        if request.method == "POST" and decision not in {"confirm", "reject"}:
            return HttpResponseBadRequest("无效的审核操作。")
        if decision == "reject":
            try:
                reject_recharge(recharge.pk, reviewed_by=request.user)
            except RechargeError as exc:
                self.message_user(request, str(exc), messages.ERROR)
            else:
                self.message_user(request, "已驳回到账申请。", messages.SUCCESS)
            return redirect(change_url)

        form = RechargeApprovalForm(request.POST if request.method == "POST" else None, recharge=recharge)
        if request.method == "POST" and not form.storage_error and form.is_valid():
            try:
                confirm_recharge(recharge.pk, reviewed_by=request.user, **form.cleaned_data)
            except RechargeError as exc:
                form.add_error(None, str(exc))
            else:
                self.message_user(request, "已确认到账并记入储值余额。", messages.SUCCESS)
                return redirect(change_url)

        return TemplateResponse(request, "admin/botcore/shoprechargerequest/review.html", {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": "审核到账申请",
            "recharge": recharge,
            "change_url": change_url,
            "form": form,
        })
