"""仅在 Django 测试期间限制网络，允许本机隔离服务与 Unix 套接字。"""

import socket
from contextlib import ExitStack
from ipaddress import ip_address
from multiprocessing.util import Finalize
from unittest.mock import patch

from django.test.runner import DiscoverRunner, ParallelTestSuite


def _check_host(host, *, numeric_only=False):
    if isinstance(host, bytes):
        host = host.decode("ascii")
    if not numeric_only and host in (None, "", "localhost"):
        return
    try:
        if ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise AssertionError("离线测试禁止访问外部网络，请使用假传输或本机服务。")


def _check_peer(sock):
    # 测试可能继承已连接的套接字，不能依赖 connect 曾在本进程中执行。
    try:
        peer = sock.getpeername()
    except OSError as error:
        raise AssertionError("离线测试无法确认连接目标。") from error
    _check_host(peer[0], numeric_only=True)


def _local_only(name, method):
    def checked(sock, *args, **kwargs):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            if name in ("connect", "connect_ex"):
                # 底层套接字只接收已核验的数字地址，防止检查后再次解析主机名。
                _check_host(args[-1][0], numeric_only=True)
            else:
                destination = None
                if name == "sendto":
                    destination = args[-1]
                elif name == "sendmsg":
                    destination = args[3] if len(args) >= 4 else kwargs.get("address")
                if destination is not None:
                    _check_host(destination[0], numeric_only=True)
                # 流式套接字可能忽略显式目标，始终核对实际对端。
                if destination is None or sock.type == socket.SOCK_STREAM:
                    _check_peer(sock)
        return method(sock, *args, **kwargs)

    return checked


def _local_lookup(resolve):
    def checked(host, *args, **kwargs):
        _check_host(host)
        return resolve(host, *args, **kwargs)

    return checked


def _deny_reverse_lookup(host, /):
    # 即使是回环地址，系统反查也可能向外部 DNS 发送请求。
    raise AssertionError("离线测试禁止反向 DNS 查询，请使用假解析器。")


def _numeric_nameinfo(resolve):
    def checked(address, flags, /):
        numeric = socket.NI_NUMERICHOST | socket.NI_NUMERICSERV
        if flags & numeric != numeric:
            raise AssertionError("离线测试只允许查询数字回环地址和端口。")
        _check_host(address[0], numeric_only=True)
        return resolve(address, flags)

    return checked


def _offline_sockets() -> ExitStack:
    with ExitStack() as checks:
        for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex"):
            checks.enter_context(patch.object(socket, name, _local_lookup(getattr(socket, name))))
        checks.enter_context(patch.object(socket, "gethostbyaddr", _deny_reverse_lookup))
        checks.enter_context(patch.object(socket, "getnameinfo", _numeric_nameinfo(socket.getnameinfo)))
        for name in ("connect", "connect_ex", "sendto", "send", "sendall", "sendfile", "sendmsg"):
            if hasattr(socket.socket, name):
                checks.enter_context(patch.object(socket.socket, name, _local_only(name, getattr(socket.socket, name))))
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
