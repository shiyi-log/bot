import subprocess
import sys
from pathlib import Path

from django.test import SimpleTestCase


ROOT_DIR = Path(__file__).resolve().parents[2]


class StartupSettingsTests(SimpleTestCase):
    @staticmethod
    def run_settings_probe(**environment):
        return subprocess.run(
            [sys.executable, "-c", "from config.settings import DEBUG; print(int(DEBUG))"],
            cwd=ROOT_DIR,
            env={
                "PYTHON_DOTENV_DISABLED": "1",
                "ENABLE_TELEGRAM_NETWORK": "0",
                "ENABLE_TELEGRAM_ACCOUNT_NETWORK": "0",
                "ENABLE_TRON_NETWORK": "0",
                **environment,
            },
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_debug_defaults_to_disabled_with_both_keys_configured(self):
        result = self.run_settings_probe(
            SECRET_KEY="offline-settings-signing-fixture",
            CONFIG_ENCRYPTION_KEY="offline-settings-encryption-fixture",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "0")

    def test_signing_key_must_be_configured_in_debug_and_production(self):
        for debug in ("0", "1"):
            for value in (None, " ", "dev-only-secret-key", " CHANGE-ME-IN-PRODUCTION "):
                with self.subTest(debug=debug, value=value):
                    signing = {} if value is None else {"SECRET_KEY": value}
                    result = self.run_settings_probe(
                        DEBUG=debug, CONFIG_ENCRYPTION_KEY="offline-settings-encryption-fixture", **signing,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("必须设置 SECRET_KEY", result.stderr)

    def test_production_rejects_an_unset_or_blank_config_encryption_key(self):
        for value in (None, "", " \t "):
            with self.subTest(value=value):
                encryption = {} if value is None else {"CONFIG_ENCRYPTION_KEY": value}
                result = self.run_settings_probe(
                    DJANGO_ENV="production", DEBUG="0", SECRET_KEY="offline-settings-signing-fixture", **encryption,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("必须设置 CONFIG_ENCRYPTION_KEY", result.stderr)

    def test_explicit_production_accepts_disabled_debug(self):
        result = self.run_settings_probe(
            DJANGO_ENV="production",
            DEBUG="0",
            SECRET_KEY="offline-settings-signing-fixture",
            CONFIG_ENCRYPTION_KEY="offline-settings-encryption-fixture",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "0")

    def test_explicit_production_rejects_enabled_debug(self):
        result = self.run_settings_probe(
            DJANGO_ENV="production",
            DEBUG="1",
            SECRET_KEY="offline-settings-signing-fixture",
            CONFIG_ENCRYPTION_KEY="offline-settings-encryption-fixture",
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DJANGO_ENV=production 时必须关闭 DEBUG", result.stderr)

    def test_explicit_debug_accepts_a_signing_key_without_config_encryption_key(self):
        result = self.run_settings_probe(DEBUG="1", SECRET_KEY="offline-settings-signing-fixture")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "1")
