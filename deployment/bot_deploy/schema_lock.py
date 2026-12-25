"""协调托管 SQLite 在线扩展和 Django 请求，静态资源不参与。"""

from __future__ import annotations

import fcntl
import os
from collections.abc import Iterable, Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

if TYPE_CHECKING:
    from wsgiref.types import StartResponse, WSGIApplication, WSGIEnvironment


def open_schema_lock(root: Path, *, admission: bool = False) -> BinaryIO:
    path = root / (".schema-admission.lock" if admission else ".schema.lock")
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    return os.fdopen(descriptor, "r+b")


class _Response:
    def __init__(self, body: Iterable[bytes], resources: ExitStack):
        self.body = body
        self.resources = resources

    def close(self) -> None:
        # 客户端可能在第一次迭代前断开，WSGI 的显式 close 同样必须释放锁。
        self.resources.close()

    def __iter__(self) -> Iterator[bytes]:
        try:
            # 由 ExitStack 统一关闭底层流，客户端中断时避免重复转发 close。
            for chunk in self.body:
                yield chunk
        finally:
            self.close()


def guard_requests(application: WSGIApplication, root: Path) -> WSGIApplication:
    def guarded(environ: WSGIEnvironment, start_response: StartResponse) -> _Response:
        with ExitStack() as resources:
            # 只在登记请求期间持有入口锁。迁移可暂停新请求进入，等待在途响应排空。
            with open_schema_lock(root, admission=True) as admission:
                fcntl.flock(admission, fcntl.LOCK_SH)
                lock = resources.enter_context(open_schema_lock(root))
                fcntl.flock(lock, fcntl.LOCK_SH)
            body = application(environ, start_response)
            if hasattr(body, "close"):
                resources.callback(body.close)
            return _Response(body, resources.pop_all())

    return guarded
