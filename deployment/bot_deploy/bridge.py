"""更换托管镜像时由 Gunicorn --preload 单独运行的原版本 Web。"""

from __future__ import annotations

import os
import re
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING

from .state import State, StateError

if TYPE_CHECKING:
    from collections.abc import Iterable
    from wsgiref.types import StartResponse, WSGIApplication, WSGIEnvironment


class Bridge:
    def __init__(self, application: WSGIApplication, marker: str, reservation: ExitStack):
        self.application = application
        self.marker = marker
        # 预加载的主进程持锁，所有工作进程退出且主进程结束后由操作系统释放。
        self.reservation = reservation

    def __call__(self, environ: WSGIEnvironment, start_response: StartResponse) -> Iterable[bytes]:
        if environ["PATH_INFO"] != "/deployment-health/" or environ["REQUEST_METHOD"] != "GET":
            return self.application(environ, start_response)

        def identify(status, headers, exc_info=None):
            return start_response(status, [*headers, ("X-Bot-Handoff", self.marker)], exc_info)

        return self.application(environ, identify)


def create_application() -> Bridge:
    marker = os.environ.get("BOT_BRIDGE_NAME", "")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,126}", marker):
        raise StateError("临时 Web 标识无效。")
    state = State(Path(os.environ["BOT_DEPLOY_ROOT"]))
    release = Path.cwd()
    if release.parent != state.releases or os.environ.get("SQLITE_NAME") != str(state.database):
        raise StateError("临时 Web 目录或数据库与部署卷不一致。")
    with ExitStack() as resources:
        resources.enter_context(state.reserve_handoff(release.name))
        os.environ["BOT_PREVIOUS_RELEASE"] = state.previous_version()
        from .web import application

        return Bridge(application, marker, resources.pop_all())
