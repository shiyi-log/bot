from functools import wraps

from django.conf import settings
from django.contrib.admin import AdminSite
from django.contrib.admin.apps import AdminConfig
from django.http import HttpResponseForbidden

from botcore.api.operator_access import can_review_commerce


_READ_ONLY = {"GET", "HEAD"}
_READ_WRITE = {"GET", "HEAD", "POST"}
_REVIEWER_ADMIN_ACTIONS = {
    "index": _READ_ONLY,
    "app_list": _READ_ONLY,
    "jsi18n": _READ_ONLY,
    "logout": {"POST"},
    "password_change": _READ_WRITE,
    "password_change_done": _READ_ONLY,
    "botcore_shoprechargerequest_changelist": _READ_ONLY,
    "botcore_shoprechargerequest_change": _READ_ONLY,
    "botcore_shoprechargerequest_review": _READ_WRITE,
}


class BackofficeAdminSite(AdminSite):
    def has_permission(self, request):
        if not super().has_permission(request):
            return False
        if not settings.BOT_BACKOFFICE_REQUIRE_AUTH:
            return True
        return request.user.is_superuser or can_review_commerce(request.user)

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
                url_name = getattr(request.resolver_match, "url_name", None)
                if request.method not in _REVIEWER_ADMIN_ACTIONS.get(url_name, ()):
                    return HttpResponseForbidden("当前账号没有此后台操作权限。")
            return dispatch(request, *args, **kwargs)

        return protected

    def get_app_list(self, request, app_label=None):
        apps = super().get_app_list(request, app_label)
        if not settings.BOT_BACKOFFICE_REQUIRE_AUTH or request.user.is_superuser:
            return apps

        result = []
        for app in apps:
            if app["app_label"] != "botcore":
                continue
            models = [model for model in app["models"] if model["object_name"] == "ShopRechargeRequest"]
            if models:
                result.append({**app, "models": models})
        return result


class BackofficeAdminConfig(AdminConfig):
    default_site = "botcore.backoffice_admin.BackofficeAdminSite"
