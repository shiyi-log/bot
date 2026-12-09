"""Serve the currently installed Bot release and the stable operator routes."""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from bot_deploy.state import State, StateError
from django.conf import settings
from django.core.wsgi import get_wsgi_application
from whitenoise import WhiteNoise

if TYPE_CHECKING:
    from wsgiref.types import StartResponse, WSGIApplication, WSGIEnvironment


def create_application() -> WSGIApplication:
    settings.ROOT_URLCONF = "bot_deploy.operator"
    django_app = get_wsgi_application()

    from django.contrib import admin

    frontend_app = WhiteNoise(
        django_app, root=Path(settings.BASE_DIR) / "frontend-dist", index_file=True, max_age=0,
    )
    version_ui = WhiteNoise(django_app, index_file=True, max_age=0)
    version_ui.add_files(Path("/opt/bot-version-ui"), prefix="/version-management/")
    admin_static = WhiteNoise(django_app, max_age=0)
    admin_static.add_files(Path(admin.__file__).parent / "static" / "admin", prefix="/static/admin/")
    root = Path(os.environ.get("BOT_DEPLOY_ROOT", "/var/lib/bot"))
    state = State(root)

    def dispatch(environ: WSGIEnvironment, start_response: StartResponse) -> Iterable[bytes]:
        path = environ["PATH_INFO"]
        method = environ["REQUEST_METHOD"]
        health_probe = path == "/deployment-health/" and method == "GET"
        if not health_probe:
            try:
                switching = state.journal() is not None
            except (StateError, OSError):
                switching = True
            if switching:
                start_response(
                    "503 Service Unavailable",
                    [
                        ("Content-Type", "text/plain; charset=utf-8"),
                        ("Retry-After", "2"),
                        ("Cache-Control", "no-store"),
                    ],
                )
                return [b"Bot is switching versions. Retry shortly.\n"]

        if path.startswith("/static/admin/"):
            return admin_static(environ, start_response)
        if path == "/version-management" or path.startswith("/version-management/"):
            return version_ui(environ, start_response)
        if path.strip("/").split("/", 1)[0] in {"operator", "api", "admin", "deployment-health"}:
            return django_app(environ, start_response)
        return frontend_app(environ, start_response)

    return dispatch


application = create_application()
