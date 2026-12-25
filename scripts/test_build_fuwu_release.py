"""Verify the Bot Fuwu artifacts using an isolated Git repository."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

from scripts import build_fuwu_release as builder


VERSION = "0.7.1"
ASSET = f"bot-python-{VERSION}.tar.gz"
MONITOR_BUTTON_FILES = (
    "botcore/migrations/0041_monitor_button_shortcuts.py",
    "botcore/migrations/0042_price_888_watch.py",
    "botcore/migrations/0043_price_888_button_presets.py",
    "botcore/bot/price_888_delivery.py",
    "botcore/bot/price_888_menu.py",
    "botcore/bot/price_888_quotes.py",
    "botcore/bot/subscription_drafts.py",
    "botcore/services/fragment_prices.py",
    "botcore/management/commands/process_private_messages.py",
    "botcore/bot/button_modules.py",
    "botcore/bot/button_presets.py",
    "botcore/bot/tron_subscription_menu.py",
)
NOTIFICATION_FILES = (
    "botcore/private_notices/__init__.py",
    "botcore/private_notices/migrations/0001_initial.py",
    "botcore/private_notices/migrations/0002_notification_switches.py",
    "botcore/migrations/0040_merge_button_notifications.py",
    "botcore/management/commands/deliver_private_notices.py",
    "botcore/management/commands/deliver_bark_notifications.py",
)
RECHARGE_REVIEW_API = "botcore/api/recharge_review.py"
LEGACY_REVIEW_TEMPLATE = "botcore/templates/admin/botcore/shoprechargerequest/review.html"


class BuildFuwuReleaseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repository = self.root / "repo"
        self.repository.mkdir()
        self.frontend_dist = self.root / "dist"
        self.frontend_dist.mkdir()
        (self.frontend_dist / "index.html").write_text("<html>Bot</html>", encoding="utf-8")
        (self.frontend_dist / "app.js").write_text("console.log('Bot')", encoding="utf-8")
        (self.frontend_dist / "dist.zip").write_bytes(b"redundant nested archive")
        self.git("init", "--quiet")
        self.git("config", "user.name", "Release Fixture")
        self.git("config", "user.email", "release@example.invalid")
        for name in (
            "manage.py", "LICENSE", "README.md", "uv.lock", "frontend/LICENSE", "botcore/__init__.py",
            "botcore/migrations/__init__.py", "botcore/migrations/0001_initial.py", "config/__init__.py",
            "config/settings.py", "botcore/tests/test_example.py", "scripts/start-dev.sh", "run.py", ".env.example",
            RECHARGE_REVIEW_API, *NOTIFICATION_FILES, *MONITOR_BUTTON_FILES,
        ):
            self.write_source(name, f"committed {name}\n")
        self.write_source("pyproject.toml", f'[project]\nname = "bot"\nversion = "{VERSION}"\n')
        self.revision = self.commit_sources()

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repository), *args], text=True)

    def write_source(self, name, body):
        path = self.repository / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")

    def commit_sources(self):
        self.git("add", ".")
        self.git("commit", "--quiet", "-m", "Synthetic release")
        return self.git("rev-parse", "HEAD").strip()

    def build(self, output="release", **overrides):
        options = {
            "repository": self.repository,
            "version": VERSION,
            "revision": self.revision,
            "output": self.root / output,
            "frontend_dist": self.frontend_dist,
        }
        return builder.build_release(**(options | overrides))

    def test_archives_committed_runtime_and_frontend_with_matching_manifest(self):
        self.write_source("config/settings.py", "uncommitted source")
        self.write_source("botcore/uncommitted.py", "untracked source")
        self.write_source(".env", "synthetic private local configuration")
        manifest = self.build()
        output = self.root / "release"
        self.assertEqual({path.name for path in output.iterdir()}, {ASSET, "SHA256SUMS", "manifest.json"})
        self.assertEqual(json.loads((output / "manifest.json").read_bytes()), manifest)
        self.assertEqual(manifest["schemaVersion"], 1)
        self.assertEqual(manifest["project"], "bot")
        self.assertEqual(manifest["repository"], "shiyi-work/bot")
        self.assertEqual(manifest["version"], VERSION)
        self.assertEqual(manifest["tag"], f"v{VERSION}")
        self.assertEqual(manifest["revision"], self.revision)
        self.assertEqual(manifest["releaseId"], f"bot-v{VERSION}")
        self.assertEqual(manifest["channel"], "stable")
        self.assertFalse(manifest["draft"])
        self.assertFalse(manifest["prerelease"])
        bundle = output / ASSET
        digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
        self.assertEqual(manifest["assets"], {
            "python": [{"name": ASSET, "path": ASSET, "size": bundle.stat().st_size, "sha256": digest}],
        })
        checksums = (output / "SHA256SUMS").read_bytes()
        self.assertEqual(checksums, f"{digest}  {ASSET}\n".encode())
        self.assertEqual(manifest["checksums"], {
            "name": "SHA256SUMS", "sha256": hashlib.sha256(checksums).hexdigest(), "entries": {ASSET: digest},
        })
        prefix = f"bot-{VERSION}/"
        with tarfile.open(bundle) as archive:
            self.assertEqual(set(archive.getnames()), {
                prefix + name for name in (
                    "manage.py", "LICENSE", "README.md", "pyproject.toml", "uv.lock", "botcore/__init__.py",
                    "botcore/migrations/__init__.py", "botcore/migrations/0001_initial.py", "config/__init__.py",
                    "config/settings.py", "frontend-dist/LICENSE", "frontend-dist/app.js", "frontend-dist/index.html",
                    RECHARGE_REVIEW_API, *NOTIFICATION_FILES, *MONITOR_BUTTON_FILES,
                )
            })
            settings = archive.extractfile(prefix + "config/settings.py").read()
            frontend_license = archive.extractfile(prefix + "frontend-dist/LICENSE").read()
            self.assertEqual(settings, b"committed config/settings.py\n")
            self.assertEqual(frontend_license, b"committed frontend/LICENSE\n")
            self.assertNotIn(prefix + LEGACY_REVIEW_TEMPLATE, archive.getnames())

    def test_rebuilding_a_legacy_commit_keeps_its_review_template(self):
        (self.repository / RECHARGE_REVIEW_API).unlink()
        self.write_source(LEGACY_REVIEW_TEMPLATE, "旧版审核模板")
        self.build(revision=self.commit_sources())
        with tarfile.open(self.root / "release" / ASSET) as archive:
            template = archive.extractfile(f"bot-{VERSION}/{LEGACY_REVIEW_TEMPLATE}")
            self.assertEqual(template.read().decode(), "旧版审核模板")

    def test_repeated_builds_are_byte_identical_and_preserve_existing_output(self):
        self.build("first")
        os.utime(self.frontend_dist / "app.js", (1, 1))
        (self.frontend_dist / "app.js").chmod(0o755)
        self.build("second")
        for name in (ASSET, "SHA256SUMS", "manifest.json"):
            self.assertEqual((self.root / "first" / name).read_bytes(), (self.root / "second" / name).read_bytes())
        with self.assertRaisesRegex(builder.BuildError, "already exists"):
            self.build("first")
        empty = self.root / "empty"
        empty.mkdir()
        with self.assertRaisesRegex(builder.BuildError, "already exists"):
            self.build("empty")
        self.assertEqual(list(empty.iterdir()), [])

    def test_rejects_bad_versions_and_revisions(self):
        for version in ("v0.7.1", "0.7.10", "0.7.2", "0.7.1/../other"):
            with self.subTest(version=version), self.assertRaises(builder.BuildError):
                self.build(version=version)
        blob = self.git("rev-parse", self.revision + ":manage.py").strip()
        for revision in ("HEAD", self.revision[:12], "f" * 40, blob):
            with self.subTest(revision=revision), self.assertRaises(builder.BuildError):
                self.build(revision=revision)
        self.assertFalse((self.root / "release").exists())

    def test_rejects_committed_runtime_secrets_and_links(self):
        link = self.repository / "config/linked.py"
        link.symlink_to("settings.py")
        with self.assertRaisesRegex(builder.BuildError, "symbolic links"):
            self.build(revision=self.commit_sources())
        link.unlink()
        self.write_source("botcore/credentials.json", "synthetic private configuration")
        with self.assertRaisesRegex(builder.BuildError, "unsafe or sensitive path"):
            self.build(revision=self.commit_sources())
        self.assertFalse((self.root / "release").exists())

    def test_rejects_missing_required_sources(self):
        (self.repository / "config/settings.py").unlink()
        with self.assertRaisesRegex(builder.BuildError, "missing required Bot runtime"):
            self.build(revision=self.commit_sources())
        self.assertFalse((self.root / "release").exists())

    def test_rejects_unsafe_frontend_names_symlinks_and_missing_index(self):
        for name in (".env", "credentials.json", "private.key", "client.session", r"a\b.js", "app.js.map"):
            with self.subTest(name=name):
                candidate = self.frontend_dist / name
                candidate.write_text("synthetic private input", encoding="utf-8")
                try:
                    with self.assertRaises(builder.BuildError):
                        self.build()
                finally:
                    candidate.unlink()
        link = self.frontend_dist / "linked.js"
        link.symlink_to("app.js")
        with self.assertRaisesRegex(builder.BuildError, "symbolic links"):
            self.build()
        link.unlink()
        (self.frontend_dist / "index.html").unlink()
        with self.assertRaisesRegex(builder.BuildError, "nonempty index.html"):
            self.build()
        self.assertFalse((self.root / "release").exists())

    def test_cli_uses_the_documented_arguments_and_reports_existing_output(self):
        command = [
            sys.executable, str(Path(builder.__file__)), "--repository", str(self.repository), "--version", VERSION,
            "--revision", self.revision, "--frontend-dist", str(self.frontend_dist), "--output", str(self.root / "cli"),
        ]
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / "cli" / ASSET).is_file())
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("already exists", result.stderr)
        self.assertNotIn(str(self.root), result.stderr)
