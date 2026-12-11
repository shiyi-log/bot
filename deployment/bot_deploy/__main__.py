"""Start the Docker supervisor or run a managed maintenance command."""

import argparse
import fcntl
import os
import signal
import sys
from pathlib import Path
from threading import Event

from .releases import DEFAULT_RELEASE_URL, ReleaseError, ReleaseSource
from .runtime import Runtime, RuntimeFailure, health
from .state import State, StateError
from .supervisor import Supervisor, deployment_lock, failure_message


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("health")
    manage = commands.add_parser("manage", add_help=False)
    manage.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    state = State(Path(os.getenv("BOT_DEPLOY_ROOT", "/var/lib/bot")).absolute())
    try:
        if args.command == "health":
            version = state.current_version()
            return int(version is None or state.journal() is not None or health() != version)
        runtime = Runtime(state.database)
        state.initialize()
        os.umask(0o077)
        if args.command == "manage":
            with deployment_lock(state.root / ".maintenance.lock", fcntl.LOCK_SH | fcntl.LOCK_NB):
                version = state.current_version()
                if version is None or state.journal() is not None:
                    raise RuntimeFailure("当前没有可维护的 Bot 版本。")
                return runtime.manage(state.releases / version, *args.arguments, interactive=True)
        stopping = Event()
        signal.signal(signal.SIGTERM, lambda *_: stopping.set())
        signal.signal(signal.SIGINT, lambda *_: stopping.set())
        with deployment_lock(state.root / ".supervisor.lock", fcntl.LOCK_EX | fcntl.LOCK_NB):
            source = ReleaseSource(os.getenv("BOT_RELEASE_URL", DEFAULT_RELEASE_URL))
            Supervisor(state, source, runtime).run(stopping.is_set)
    except BlockingIOError:
        print("已有维护或版本切换进程持有部署锁。", file=sys.stderr, flush=True)
        return 1
    except (ReleaseError, RuntimeFailure, StateError, OSError, ValueError) as error:
        print(failure_message(error), file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
