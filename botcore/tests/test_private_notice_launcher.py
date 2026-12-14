"""验证本地启动器的可选投递进程，所有服务和端口探测都用替身。"""

import os
import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


class PrivateNoticeLauncherTests(unittest.TestCase):
    def setUp(self):
        project = Path(__file__).resolve().parents[2]
        root = Path(self.enterContext(TemporaryDirectory()))
        self.script = root / "scripts/start-dev.sh"
        self.script.parent.mkdir()
        shutil.copyfile(project / "scripts/start-dev.sh", self.script)
        (root / "botcore").symlink_to(project / "botcore", target_is_directory=True)
        (root / "frontend").mkdir()
        (root / "pyproject.toml").write_text('version = "0.0.0"\n')
        tools = root / ".venv/bin"
        tools.mkdir(parents=True)
        self.stopped = root / "stopped"
        self.env = {
            "PATH": f"{tools}{os.pathsep}{os.defpath}", "BACKEND_HOST": "0.0.0.0",
            "ENABLE_TELEGRAM_NETWORK": "0", "ENABLE_TELEGRAM_ACCOUNT_NETWORK": "0",
            "ENABLE_TRON_NETWORK": "0", "PYTHON_DOTENV_DISABLED": "1", "STOPPED": str(self.stopped),
        }
        for command, body in {
            "lsof": "exit 1",
            "pnpm": "sleep 1.5; exit 7",
            "python": """
case "$3" in
  runserver) exec sleep 6 ;;
  deliver_private_notices)
    echo "notice $ENABLE_PRIVATE_NOTICE_NETWORK $ENABLE_TELEGRAM_NETWORK $ENABLE_TELEGRAM_ACCOUNT_NETWORK $*"
    if [[ -n "$NOTICE_EXIT" ]]; then exit "$NOTICE_EXIT"; fi
    trap 'touch "$STOPPED"; exit 0' TERM
    for i in {1..60}; do sleep 0.1; done
    ;;
esac
""",
        }.items():
            path = tools / command
            path.write_text(f"#!/bin/bash\n{body}\n")
            path.chmod(0o755)

    def launch(self, **options):
        result = subprocess.run(
            ["bash", str(self.script), "--debug"], env={**self.env, **options},
            capture_output=True, encoding="utf-8", timeout=10,
        )
        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        return result

    def test_disabled_by_default(self):
        result = self.launch()
        self.assertNotIn("deliver_private_notices", result.stdout)

    def test_enabled_worker_stops_with_web(self):
        result = self.launch(ENABLE_PRIVATE_NOTICE_NETWORK="1")
        self.assertIn("notice 1 0 0 -u manage.py deliver_private_notices --local-launcher --verbosity 2", result.stdout)
        self.assertTrue(self.stopped.is_file())

    def test_worker_failure_leaves_web_running(self):
        result = self.launch(ENABLE_PRIVATE_NOTICE_NETWORK="1", NOTICE_EXIT="6")
        self.assertIn("第三方私聊通知进程异常退出。 退出码=6", result.stderr)
        self.assertIn("服务=Vite 退出码=7", result.stderr)
