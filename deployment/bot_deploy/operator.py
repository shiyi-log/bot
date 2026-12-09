"""Expose authenticated deployment controls to the Vben release module."""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import asdict
from pathlib import Path

from bot_deploy.releases import DEFAULT_RELEASE_URL, ReleaseError, ReleaseSource
from bot_deploy.state import TERMINAL_STATUSES, Job, State, StateError
from django.conf import settings
from django.contrib.auth import login, logout
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.models import AbstractBaseUser, AnonymousUser
from django.db import DatabaseError
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import redirect
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET, require_http_methods, require_safe

from botcore.models import TelegramBot
from config.urls import urlpatterns as bot_urls


def is_operator(user: AbstractBaseUser | AnonymousUser) -> bool:
    """Authorize an active Django superuser session."""
    return user.is_authenticated and user.is_active and user.is_superuser


def _deployment_state() -> State:
    return State(Path(os.environ.get("BOT_DEPLOY_ROOT", "/var/lib/bot")))


def _job_data(job: Job | None) -> dict[str, str] | None:
    return asdict(job) if job is not None else None


def _detail(message: str, status: int) -> JsonResponse:
    return JsonResponse({"detail": message}, status=status)


@sensitive_variables()
def _json_object(request: HttpRequest) -> dict[str, object] | None:
    if request.content_type != "application/json":
        return None
    try:
        payload = json.loads(request.body)
    except (ValueError, RecursionError):
        return None
    return payload if isinstance(payload, dict) else None


def release_catalog(current_version: str) -> dict[str, str | list[str]]:
    """Read available release directions independently from Fuwu."""
    try:
        source = ReleaseSource(os.environ.get("BOT_RELEASE_URL", DEFAULT_RELEASE_URL))
    except ReleaseError:
        return {"upgrade_error": "Fuwu 发行源配置无效。", "rollback_error": "Fuwu 发行源配置无效。"}
    catalog: dict[str, str | list[str]] = {}
    try:
        latest = source.latest().version
        if latest > current_version:
            catalog["upgrade_version"] = latest
    except ReleaseError:
        catalog["upgrade_error"] = "暂时无法查询 Fuwu 稳定版本。"
    try:
        catalog["rollback_versions"] = sorted(
            {release.version for release in source.versions() if release.version < current_version},
            reverse=True,
        )
    except ReleaseError:
        catalog["rollback_error"] = "暂时无法查询 Fuwu 历史版本。"
    return catalog


@never_cache
@require_GET
def deployment(request: HttpRequest) -> JsonResponse:
    """Supply CSRF on entry and show release options to operators."""
    authenticated = is_operator(request.user)
    response: dict[str, object] = {
        "authenticated": authenticated,
        "csrf_token": get_token(request),
        "current_version": None,
        "upgrade_version": None,
        "rollback_versions": [],
        "upgrade_error": None,
        "rollback_error": None,
        "job": None,
    }
    if authenticated:
        state = _deployment_state()
        try:
            current_version = state.current_version()
            job = state.job()
        except StateError:
            return _detail("暂时无法读取版本状态。", 503)
        response.update(current_version=current_version, job=_job_data(job))
        if current_version and (job is None or job.status in TERMINAL_STATUSES):
            response.update(release_catalog(current_version))
    return JsonResponse(response)


@never_cache
@csrf_protect
@require_http_methods(["POST", "DELETE"])
@sensitive_variables()
def deployment_session(request: HttpRequest) -> HttpResponse:
    """Start or end the Django operator session from within Vben."""
    if request.method == "DELETE":
        logout(request)
        return HttpResponse(status=204)

    payload = _json_object(request)
    if payload is None or not all(isinstance(payload.get(field), str) for field in ("username", "password")):
        return _detail("请输入账号和密码。", 400)
    form = AuthenticationForm(request, data=payload)
    if not form.is_valid() or not is_operator(form.get_user()):
        return _detail("账号或密码无效，或账号没有版本管理权限。", 403)
    login(request, form.get_user())
    return JsonResponse({"csrf_token": get_token(request)})


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST"])
def deployment_jobs(request: HttpRequest) -> JsonResponse:
    """Queue one confirmed version change or report the most recent job."""
    if not is_operator(request.user):
        status = 403 if request.user.is_authenticated else 401
        return _detail("请使用 Django 超级管理员账号登录版本管理。", status)

    state = _deployment_state()
    if request.method == "GET":
        try:
            return JsonResponse({"current_version": state.current_version(), "job": _job_data(state.job())})
        except StateError:
            return _detail("暂时无法读取版本状态。", 503)

    payload = _json_object(request)
    if payload is None:
        return _detail("版本切换请求格式无效。", 400)
    if payload.get("confirm") is not True:
        return _detail("请确认版本切换。", 400)
    action = payload.get("action")
    source = payload.get("source_version")
    target = payload.get("target_version")
    if not (isinstance(action, str) and isinstance(source, str) and isinstance(target, str)):
        return _detail("版本切换请求格式无效。", 400)
    try:
        job = state.enqueue(action, source, target)
    except StateError as error:
        return _detail(str(error), 409)
    return JsonResponse({"job": _job_data(job)}, status=202)


@never_cache
@require_safe
def legacy_operator(request: HttpRequest) -> HttpResponse:
    """Keep old bookmarks working through the Vben release route."""
    return redirect("/version-management/#/admin/releases")


@never_cache
@require_GET
def deployment_health(request: HttpRequest) -> JsonResponse:
    """Check the running release against its live database."""
    try:
        with (Path(settings.BASE_DIR) / "pyproject.toml").open("rb") as metadata:
            version = tomllib.load(metadata)["project"]["version"]
        TelegramBot.objects.exists()
    except (DatabaseError, OSError, ValueError, KeyError):
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"version": version, "status": "ok"})


urlpatterns = [
    path("deployment-health/", deployment_health, name="bot-deploy-health"),
    path("api/deployment/", deployment, name="bot-deploy-state"),
    path("api/deployment/session/", deployment_session, name="bot-deploy-session"),
    path("api/deployment/jobs/", deployment_jobs, name="bot-deploy-jobs"),
    *(
        path(route, legacy_operator)
        for route in ("operator/", "operator/login/", "operator/logout/", "operator/releases/")
    ),
    *bot_urls,
]
