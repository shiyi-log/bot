from functools import wraps

from django.conf import settings
from django.contrib.admin import AdminSite, ModelAdmin
from django.contrib.admin.apps import AdminConfig
from django.db import DatabaseError
from django.http import HttpResponseForbidden


class BackofficeAdminSite(AdminSite):
    def has_permission(self, request):
        return super().has_permission(request) and (
            not settings.BOT_BACKOFFICE_REQUIRE_AUTH or request.user.is_superuser
        )

    def admin_view(self, view, cacheable=False):
        dispatch = super().admin_view(view, cacheable=cacheable)

        @wraps(dispatch)
        def protected(request, *args, **kwargs):
            user = request.user
            if (
                settings.BOT_BACKOFFICE_REQUIRE_AUTH
                and user.is_authenticated and user.is_active and user.is_staff
                and not user.is_superuser
            ):
                return HttpResponseForbidden("当前账号没有此后台操作权限。")
            return dispatch(request, *args, **kwargs)

        return protected

    def get_app_list(self, request, app_label=None):
        if not self.has_permission(request):
            return []
        return super().get_app_list(request, app_label)


class BackofficeAdminConfig(AdminConfig):
    default_site = "botcore.backoffice_admin.BackofficeAdminSite"


class ModuleModelAdmin(ModelAdmin):
    """仅业务模型受开关约束，账号和用户组沿用 Django 管理站权限。"""

    module_key: str | None

    def module_available(self, request):
        # 本文件也是配置入口，需在 Django 完成应用加载后再导入业务模型。
        from botcore.api.module_middleware import request_disabled_modules

        try:
            # 常驻模型仍须读取可选字段的状态，读取失败时不能提交含未知字段的表单。
            disabled = request_disabled_modules(request)
            return self.module_key is None or self.module_key not in disabled
        except DatabaseError:
            return False

    def has_module_permission(self, request):
        return self.module_available(request) and super().has_module_permission(request)

    def has_view_permission(self, request, obj=None):
        return self.module_available(request) and super().has_view_permission(request, obj)

    def has_change_permission(self, request, obj=None):
        return self.module_available(request) and super().has_change_permission(request, obj)

    def has_add_permission(self, request):
        return self.module_available(request) and super().has_add_permission(request)

    def has_delete_permission(self, request, obj=None):
        return self.module_available(request) and super().has_delete_permission(request, obj)
