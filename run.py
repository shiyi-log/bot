#!/usr/bin/env python3
"""执行数据库迁移并启动 Django 后端和 Vben 前端的本地入口。"""

import argparse
import os
from pathlib import Path

from botcore.runtime_logging import format_runtime_event


def main() -> None:
    parser = argparse.ArgumentParser(
        description="执行数据库迁移并启动 Django 和 Vben。"
    )
    parser.add_argument("--with-bot", action="store_true", help="启动 Telegram 机器人轮询并在本终端打印日志。")
    parser.add_argument("--debug", action="store_true", help="打印端口检查、服务进程和机器人轮询的调试日志。")
    options = parser.parse_args()
    arguments = []
    if options.with_bot:
        arguments.append("--with-bot")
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
