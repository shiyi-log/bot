"""Gunicorn 子进程在接收真实连接之前向托管进程报告就绪。"""

import json
import os
import select
import socket
from pathlib import Path
from wsgiref.util import setup_testing_defaults

from .state import State


def _probe(application, version: str) -> None:
    # 在当前进程里走真实 WSGI 和数据库检查。此时公开端口仍由上一版应答。
    environ = {
        "REQUEST_METHOD": "GET",
        "PATH_INFO": "/deployment-health/",
        "HTTP_HOST": "127.0.0.1:2000",
        "SERVER_NAME": "127.0.0.1",
        "SERVER_PORT": "2000",
        "REMOTE_ADDR": "127.0.0.1",
    }
    setup_testing_defaults(environ)
    statuses = []

    def start_response(status, headers, exc_info=None):
        statuses.append(status)

    response = application(environ, start_response)
    try:
        body = b"".join(response)
    finally:
        if hasattr(response, "close"):
            response.close()
    if statuses != ["200 OK"] or json.loads(body) != {"version": version, "status": "ok"}:
        raise RuntimeError("候选进程未通过应用和数据库检查。")


def post_worker_init(worker) -> None:
    """Gunicorn 在加载 WSGI 后、进入 accept 循环前调用。"""
    version = Path.cwd().name
    _probe(worker.wsgi, version)
    with socket.socket(fileno=int(os.environ["BOT_HANDOFF_FD"])) as gate:
        # 进程 fork 后才创建独占的存活通道。进程退出时对端收到 EOF，不能沿用其就绪记录。
        if not select.select([gate], [], [], 0)[0]:
            alive, proof = socket.socketpair()
            with alive, proof:
                socket.send_fds(gate, [b"R"], [proof.fileno()])
                while worker.alive:
                    worker.notify()
                    if select.select([gate], [], [], 0.25)[0]:
                        break
        # 所有进程共享同一读端。只查看、不消费放行字节，不能将意外断连当作放行。
        if not worker.alive or gate.recv(1, socket.MSG_PEEK) != b"G":
            raise RuntimeError("未收到托管进程的切换确认。")
    if State(Path(os.environ["BOT_DEPLOY_ROOT"])).current_version() != version:
        raise RuntimeError("候选版本未被选中，进程退出。")
