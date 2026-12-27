"""仅在 Django 测试期间限制网络，允许本机隔离服务与 Unix 套接字。"""

import socket
from contextlib import ExitStack
from ipaddress import ip_address
from unittest.mock import patch

from django.test.runner import DiscoverRunner


def _check_host(host):
    if isinstance(host, bytes):
        host = host.decode("ascii")
    if host in (None, "", "localhost"):
        return
    try:
        if ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise AssertionError("离线测试禁止访问外部网络，请使用假传输或本机服务。")


def _local_only(method):
    def checked(sock, *args, **kwargs):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            _check_host(args[-1][0])
        return method(sock, *args, **kwargs)

    return checked


class OfflineRunner(DiscoverRunner):
    def run_tests(self, *args, **kwargs):
        resolve = socket.getaddrinfo

        def local_lookup(host, *params, **options):
            _check_host(host)
            return resolve(host, *params, **options)

        with ExitStack() as checks:
            checks.enter_context(patch.object(socket, "getaddrinfo", local_lookup))
            for name in ("connect", "connect_ex", "sendto"):
                checks.enter_context(patch.object(socket.socket, name, _local_only(getattr(socket.socket, name))))
            return super().run_tests(*args, **kwargs)
