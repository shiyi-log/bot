"""Install dependencies and own the Bot HTTP and optional network processes."""

import json
import os
import signal
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from time import monotonic, sleep
from urllib.request import ProxyHandler, build_opener

HEALTH_URL = "http://127.0.0.1:2000/deployment-health/"
WORKER_RETRY_SECONDS = 15


class RuntimeFailure(Exception):
    """A runtime step failed with a message safe for the operator."""


def health() -> str | None:
    try:
        with build_opener(ProxyHandler({})).open(HEALTH_URL, timeout=2) as response:
            result = json.load(response)
            if isinstance(result, dict) and result.get("status") == "ok" and isinstance(result.get("version"), str):
                return result["version"]
    except (OSError, ValueError):
        pass
    return None


class Runtime:
    def __init__(self, database: Path):
        if os.getenv("DATABASE_URL", "").strip() or os.getenv("BOT_EXTERNAL_DATABASE_CONFIGURED") == "1":
            raise RuntimeFailure(
                "托管在线升级使用 SQLite。请清空托管配置中的 DATABASE_URL，或直接运行 Django 使用 MySQL。"
            )
        self.env = {
            **os.environ,
            "BOT_DEPLOY_ROOT": str(database.parent.parent),
            "DJANGO_SETTINGS_MODULE": "config.settings",
            "PYTHON_DOTENV_DISABLED": "1",
            "SQLITE_NAME": str(database),
        }
        self.python_path = self.env.get("PYTHONPATH", "")
        self.web: subprocess.Popen | None = None
        self.worker_release: Path | None = None
        self.workers: dict[str, subprocess.Popen] = {}
        self.worker_retry_at: dict[str, float] = {}
        self.worker_commands: list[str] = []

    def _worker_commands(self, release: Path) -> list[str]:
        commands = []
        commands_dir = release / "botcore/management/commands"
        if self.env.get("ENABLE_TELEGRAM_NETWORK") == "1":
            commands.append("run_bot")
            for command in ("deliver_tron_notifications", "process_private_messages"):
                if (commands_dir / f"{command}.py").is_file():
                    commands.append(command)
        if self.env.get("ENABLE_TRON_NETWORK") == "1":
            commands.extend(("monitor_tron", "scan_tron_blocks"))
        if (
            self.env.get("ENABLE_TELEGRAM_ACCOUNT_NETWORK") == "1"
            or (self.env.get("ENABLE_TRON_NETWORK") == "1" and self.env.get("TRON_PENDING_API_URL", "").strip())
        ) and (commands_dir / "monitor_freeze_sources.py").is_file():
            commands.append("monitor_freeze_sources")
        if self.env.get("ENABLE_PRIVATE_NOTICE_NETWORK") == "1" and (
            release / "botcore/management/commands/deliver_private_notices.py"
        ).is_file():
            commands.append("deliver_private_notices")
        if self.env.get("ENABLE_BARK_NETWORK") == "1" and (commands_dir / "deliver_bark_notifications.py").is_file():
            commands.append("deliver_bark_notifications")
        return commands

    def command(self, release: Path, *args: str) -> list[str]:
        return [str(release / ".venv/bin/python"), *args]

    def environment(self, release: Path) -> dict[str, str]:
        return {**self.env, "PYTHONPATH": os.pathsep.join(filter(None, [self.python_path, str(release)]))}

    def run(self, release: Path, args: list[str], *, interactive: bool = False) -> int:
        try:
            return subprocess.run(
                args,
                cwd=release,
                env=self.environment(release),
                timeout=None if interactive else 240,
                stdout=None if interactive else subprocess.DEVNULL,
                stderr=None if interactive else subprocess.DEVNULL,
                check=False,
            ).returncode
        except (OSError, subprocess.TimeoutExpired) as error:
            raise RuntimeFailure("运行命令失败或超时。") from error

    def install(self, release: Path) -> None:
        status = self.run(release, ["uv", "sync", "--locked", "--no-dev", "--python", sys.executable])
        if status:
            raise RuntimeFailure("安装目标版本的锁定依赖失败。")
        status = self.manage(release, "check")
        if status:
            raise RuntimeFailure("目标版本未通过 Django 系统检查。")

    def manage(self, release: Path, *args: str, interactive: bool = False) -> int:
        return self.run(release, self.command(release, "manage.py", *args), interactive=interactive)

    def migrate(self, release: Path, operation: str) -> None:
        status = self.run(release, self.command(release, "-m", "bot_deploy.migrations", operation))
        if status == 2:
            raise RuntimeFailure("目标版本与当前数据库迁移不兼容。")
        if status:
            raise RuntimeFailure("无法验证目标版本的数据库迁移。")
        if operation != "rollback" and self.manage(release, "migrate", "--noinput"):
            raise RuntimeFailure("目标版本的数据库迁移失败。")

    def spawn(self, release: Path, *args: str) -> subprocess.Popen:
        return subprocess.Popen(
            self.command(release, *args), cwd=release, env=self.environment(release), start_new_session=True,
        )

    def start_web(self, release: Path) -> None:
        self.web = self.spawn(
            release, "-m", "gunicorn", "--bind", "0.0.0.0:2000", "--preload",
            "--workers", "2", "--graceful-timeout", "10", "--no-control-socket", "bot_deploy.web:application",
        )
        deadline = monotonic() + 30
        while self.web.poll() is None and monotonic() < deadline:
            if health() == release.name:
                return
            sleep(0.25)
        raise RuntimeFailure("目标版本启动失败或未通过 HTTP 健康检查。")

    def start_workers(self, release: Path) -> None:
        warmup = "warm_tron_address_cache"
        if self.env.get("REDIS_URL", "").strip() and (release / f"botcore/management/commands/{warmup}.py").is_file():
            try:
                status = self.manage(release, warmup)
            except RuntimeFailure:
                status = 1
            if status:
                print("TRON 监控地址缓存预热失败，继续启动后台进程。", flush=True)
        self.worker_release = release
        self.worker_commands = self._worker_commands(release)
        if "scan_tron_blocks" not in self.worker_commands:
            print(
                "tron.scan_disabled TRON 网络未启用，扫块器未启动。设置 ENABLE_TRON_NETWORK=1 后重新创建容器。",
                flush=True,
            )
        self.maintain_workers()

    def maintain_workers(self) -> None:
        if self.worker_release is None:
            return
        now = monotonic()
        for command in self.worker_commands.copy():
            child = self.workers.get(command)
            if child is not None:
                status = child.poll()
                if status is None:
                    continue
                self.workers.pop(command)
                # 无可用来源时命令返回配置错误，重启进程无法改变容器的环境变量。
                if command == "monitor_freeze_sources" and status == 78:
                    self.worker_commands.remove(command)
                    self.worker_retry_at.pop(command, None)
                    print("冻结预警来源配置不可用，请修正配置后重新创建容器。", flush=True)
                    continue
                self.worker_retry_at[command] = now + WORKER_RETRY_SECONDS
                print(f"Bot 后台命令 {command} 已退出，将重试。", flush=True)
            if self.worker_retry_at.get(command, now) <= now:
                try:
                    self.workers[command] = self.spawn(self.worker_release, "manage.py", command)
                except OSError:
                    self.worker_retry_at[command] = now + WORKER_RETRY_SECONDS
                    print(f"Bot 后台命令 {command} 启动失败，将重试。", flush=True)

    def stop(self) -> None:
        processes = list(self.workers.values())
        if self.web is not None:
            processes.append(self.web)
        for process in processes:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
        deadline = monotonic() + 12
        for process in processes:
            try:
                process.wait(timeout=max(0, deadline - monotonic()))
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            # The group can retain workers after its leader exits.
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
        self.web = None
        self.worker_release = None
        self.workers.clear()
        self.worker_retry_at.clear()
