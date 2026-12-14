from functools import wraps

from django.conf import settings
from django.contrib.admin import AdminSite
from django.contrib.admin.apps import AdminConfig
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
