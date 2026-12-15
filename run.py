#!/usr/bin/env python3
"""执行本地数据库迁移，启动 Web 服务及 Telegram 和 TRON 后台任务。"""

import argparse
import os
from pathlib import Path

from botcore.runtime_logging import format_runtime_event


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "执行数据库迁移并启动 Django 和 Vben。"
            "两个 Web 服务均使用回环 IP 时恢复 Telegram 轮询，"
            "设置 ENABLE_TRON_NETWORK=1 时自动启动 TRON 扫块和资源采样。"
        )
    )
    parser.add_argument(
        "--with-bot", action="store_true",
        help="显式启动轮询和私聊任务（含客服消息、实时查链、充值到账通知和 +888 到价提醒），包括 Web 服务使用非回环地址时。",
    )
    parser.add_argument("--with-tron-notifications", action="store_true", help="启动 TRON 通知投递，包括已到期的积压提醒。")
    parser.add_argument("--debug", action="store_true", help="打印端口检查、服务进程和后台任务的调试日志。")
    options = parser.parse_args()
    arguments = []
    if options.with_bot:
        arguments.append("--with-bot")
    if options.with_tron_notifications:
        arguments.append("--with-tron-notifications")
    if options.debug:
        arguments.append("--debug")

    # 根据本文件的位置查找启动脚本，支持从其他目录运行。
    script = Path(__file__).resolve().parent / "scripts" / "start-dev.sh"
    try:
        # 让 Bash 接管当前进程，直接接收终端信号并返回脚本的退出状态。
        os.execlp("bash", "bash", str(script), *arguments)
    except FileNotFoundError:
        parser.exit(1, format_runtime_event(
            "launcher", "ERROR", "launcher.bash_missing", "启动开发服务需要 Bash。",
        ) + "\n")


if __name__ == "__main__":
    main()
