"""仅在 Django 测试期间限制网络，允许本机隔离服务与 Unix 套接字。"""

import socket
from contextlib import ExitStack
from ipaddress import ip_address
from multiprocessing.util import Finalize
from unittest.mock import patch

from django.test.runner import DiscoverRunner, ParallelTestSuite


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


def _local_only(method, *, optional_destination=False):
    def checked(sock, *args, **kwargs):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            if optional_destination:
                # sendmsg 未指定目标时沿用已检查的连接。
                destination = args[3] if len(args) >= 4 else kwargs.get("address")
                if destination is not None:
                    _check_host(destination[0])
            else:
                _check_host(args[-1][0])
        return method(sock, *args, **kwargs)

    return checked


def _local_lookup(resolve):
    def checked(host, *args, **kwargs):
        # getnameinfo 接收包含端口的地址元组，其他解析入口直接接收主机名或地址。
        _check_host(host[0] if isinstance(host, tuple) else host)
        return resolve(host, *args, **kwargs)

    return checked


def _offline_sockets() -> ExitStack:
    with ExitStack() as checks:
        for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
            checks.enter_context(patch.object(socket, name, _local_lookup(getattr(socket, name))))
        for name in ("connect", "connect_ex", "sendto"):
            checks.enter_context(patch.object(socket.socket, name, _local_only(getattr(socket.socket, name))))
        if hasattr(socket.socket, "sendmsg"):
            sendmsg = _local_only(socket.socket.sendmsg, optional_destination=True)
            checks.enter_context(patch.object(socket.socket, "sendmsg", sendmsg))
        return checks.pop_all()


def _init_offline_worker(*args, **kwargs):
    # spawn 使用新解释器。必须先安装隔离，再让 Django 初始化应用和数据库。
    checks = _offline_sockets()
    Finalize(None, checks.close, exitpriority=0)
    ParallelTestSuite.init_worker(*args, **kwargs)


class OfflineParallelTestSuite(ParallelTestSuite):
    init_worker = _init_offline_worker


class OfflineRunner(DiscoverRunner):
    parallel_test_suite = OfflineParallelTestSuite

    def run_tests(self, *args, **kwargs):
        with _offline_sockets():
            return super().run_tests(*args, **kwargs)
