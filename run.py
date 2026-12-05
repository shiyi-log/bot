#!/usr/bin/env python3
"""执行数据库迁移并启动 Django 后端和 Vben 前端的本地入口。"""

import argparse
import os
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Apply database migrations and start Django and Vben for local development."
    )
    parser.parse_args()

    # 根据本文件的位置查找启动脚本，支持从其他目录运行。
    script = Path(__file__).resolve().parent / "scripts" / "start-dev.sh"
    try:
        # 让 Bash 接管当前进程，直接接收终端信号并返回脚本的退出状态。
        os.execlp("bash", "bash", str(script))
    except FileNotFoundError:
        parser.exit(1, "Bash is required to run the development services.\n")


if __name__ == "__main__":
    main()
