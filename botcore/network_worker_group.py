"""每条后台命令独占一个 Unix 进程组，监督器与组长任一退出都会终止该组。"""

import os
import select
import signal
import stat
import subprocess
import sys
from contextlib import suppress


def worker_groups_supported() -> bool:
    """仅在能建立、监视和回收整组进程的平台启动。"""
    return (
        os.name == "posix"
        and callable(getattr(os, "setpgid", None))
        and callable(getattr(os, "getpgrp", None))
        and callable(getattr(os, "killpg", None))
        and hasattr(signal, "SIGKILL")
        and callable(getattr(select, "poll", None))
        and hasattr(select, "POLLIN")
    )


def _watch_supervisor():
    # 组长只读监督器独占写端的管道。监督器即使遭到 SIGKILL，也会由内核关闭写端。
    if os.getpgrp() != os.getpid() or not all(stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in (0, 1)):
        raise SystemExit(1)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    os.write(1, b"1")
    os.read(0, 1)
    os.killpg(os.getpgrp(), signal.SIGKILL)


class NetworkWorkerGroup:
    def __init__(self, argv, *, cwd):
        if not worker_groups_supported():
            raise OSError("网络任务需要 Unix 进程组和 select.poll 支持。")
        # 两个进程都由监督器直接回收。先建立独立进程组，再让业务命令加入，继承原有日志输出。
        self.guard = subprocess.Popen(
            [sys.executable, "-I", "-S", __file__, "--watch-supervisor"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, process_group=0,
        )
        self.killed = False
        try:
            self.control = select.poll()
            self.control.register(self.guard.stdout, select.POLLIN)
            if not self.control.poll(2000) or self.guard.stdout.read(1) != b"1":
                raise OSError("网络任务进程组未就绪。")
            self.worker = subprocess.Popen(
                argv, cwd=cwd, stdin=subprocess.DEVNULL, process_group=self.guard.pid,
            )
        except BaseException:
            self._finish()
            raise

    def _signal(self, signum):
        # 只在组长尚未被 wait 回收时发信号，防止使用已分配给其他任务的旧进程号。
        if not self.killed:
            with suppress(ProcessLookupError):
                os.killpg(self.guard.pid, signum)

    def terminate(self):
        self._signal(signal.SIGTERM)

    def kill(self):
        self._signal(signal.SIGKILL)
        self.killed = True

    def _finish(self):
        # 主命令退出后，其派生任务可能仍在运行。清理整组后才允许同名任务重新启动。
        self.kill()
        self.guard.stdin.close()
        self.guard.stdout.close()
        self.guard.wait()

    def poll(self):
        status = self.worker.poll()
        if status is not None:
            self._finish()
        elif not self.killed and self.control.poll(0):
            # 组长意外退出时立即清理整组，尽量在本轮报告退出码，让监督器安排退避重启。
            self.kill()
            try:
                return self.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                # 不阻塞其他命令。下轮继续回收，确认退出前不能启动替代进程。
                return None
        return status

    def wait(self, timeout=None):
        status = self.worker.wait(timeout=timeout)
        self._finish()
        return status


if __name__ == "__main__" and sys.argv[1:] == ["--watch-supervisor"]:
    _watch_supervisor()
