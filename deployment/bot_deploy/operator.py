"""Django routes for authorizing operations and reading deployment state."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

from bot_deploy.releases import DEFAULT_RELEASE_URL, ReleaseError, ReleaseSource
from bot_deploy.state import TERMINAL_STATUSES, Job, State, StateError
from django.conf import settings
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.models import AbstractBaseUser, AnonymousUser
from django.contrib.auth.views import LoginView, LogoutView, redirect_to_login
from django.core.exceptions import ValidationError
from django.db import DatabaseError
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import path, reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_http_methods
from django.views.generic import RedirectView

from botcore.models import TelegramBot
from config.urls import urlpatterns as bot_urls

STATUS_LABELS = {
    "queued": "等待执行",
    "preparing": "校验并准备目标版本",
    "switching": "正在切换版本",
    "succeeded": "版本切换成功",
    "failed": "版本切换失败",
}


def is_operator(user: AbstractBaseUser | AnonymousUser) -> bool:
    """Keep release privileges independent of the Vben starter identity."""
    return user.is_authenticated and user.is_active and user.is_superuser


class OperatorAuthenticationForm(AuthenticationForm):
    def confirm_login_allowed(self, user: AbstractBaseUser) -> None:
        super().confirm_login_allowed(user)
        if not is_operator(user):
            raise ValidationError("此账号没有 Bot 版本管理权限。", code="operator_required")


class OperatorLogin(LoginView):
    authentication_form = OperatorAuthenticationForm
    template_name = "bot_deploy/login.html"
    next_page = "bot-deploy-releases"


def release_catalog(current_version: str) -> dict[str, str | list[str]]:
    try:
        source = ReleaseSource(os.environ.get("BOT_RELEASE_URL", DEFAULT_RELEASE_URL))
    except ReleaseError:
        return {"upgrade_error": "Fuwu 发行源配置无效。", "rollback_error": "Fuwu 发行源配置无效。"}
    context: dict[str, str | list[str]] = {}
    try:
        latest = source.latest().version
        if latest > current_version:
            context["upgrade_version"] = latest
    except ReleaseError:
        context["upgrade_error"] = "暂时无法查询 Fuwu 稳定版本。"
    try:
        context["rollback_versions"] = sorted(
            {release.version for release in source.versions() if release.version < current_version},
            reverse=True,
        )
    except ReleaseError:
        context["rollback_error"] = "暂时无法查询 Fuwu 历史版本。"
    return context


def job_status(job: Job | None) -> dict[str, str] | None:
    if job is None:
        return None
    return {"id": job.id, "status": job.status, "label": STATUS_LABELS[job.status]}


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST"])
def releases(request: HttpRequest) -> HttpResponse:
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path(), login_url=reverse("bot-deploy-login"))
    if not is_operator(request.user):
        return HttpResponse("此账号没有 Bot 版本管理权限。", status=403)

    state = State(Path(os.environ.get("BOT_DEPLOY_ROOT", "/var/lib/bot")))
    if request.method == "POST":
        if request.POST.get("confirm") != "1":
            return HttpResponse("请确认版本切换。", status=400)
        try:
            state.enqueue(
                request.POST.get("action", ""),
                request.POST.get("source_version", ""),
                request.POST.get("target_version", ""),
            )
        except StateError as error:
            return HttpResponse(str(error), status=409, content_type="text/plain; charset=utf-8")
        response = redirect("bot-deploy-releases")
        response.status_code = 303
        return response

    try:
        current_version = state.current_version()
        job = state.job()
    except StateError:
        return HttpResponse("暂时无法读取版本状态。", status=503)
    if request.GET.get("status") == "1":
        return JsonResponse({"job": job_status(job)})

    active = job is not None and job.status not in TERMINAL_STATUSES
    context = {
        "current_version": current_version,
        "job": job,
        "job_label": STATUS_LABELS[job.status] if job else "",
        "active": active,
    }
    if not active and current_version:
        context.update(release_catalog(current_version))
    return render(request, "bot_deploy/releases.html", context)


@never_cache
@require_GET
def deployment_health(request: HttpRequest) -> HttpResponse:
    try:
        with (Path(settings.BASE_DIR) / "pyproject.toml").open("rb") as metadata:
            version = tomllib.load(metadata)["project"]["version"]
        TelegramBot.objects.exists()
    except (DatabaseError, OSError, ValueError, KeyError):
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"version": version, "status": "ok"})


urlpatterns = [
    path("deployment-health/", deployment_health, name="bot-deploy-health"),
    path("operator/", RedirectView.as_view(pattern_name="bot-deploy-releases")),
    path("operator/login/", OperatorLogin.as_view(), name="bot-deploy-login"),
    path("operator/logout/", LogoutView.as_view(next_page="bot-deploy-login"), name="bot-deploy-logout"),
    path("operator/releases/", releases, name="bot-deploy-releases"),
    *bot_urls,
]
