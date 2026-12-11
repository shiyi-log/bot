#!/usr/bin/env python3
"""Exercise Vben version management with a public release and isolated Fuwu fixtures."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import tomllib
from functools import partial
from pathlib import Path, PurePosixPath
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from build_fuwu_release import (
    REQUIRED_FILES,
    RUNTIME_ROOTS,
    build_release,
    validate_path,
)

OFFICIAL = "0.8.1"
CANDIDATE = "0.8.2"
CORRUPT = "0.8.3"
BROKEN = "0.8.4"
PUBLIC_SOURCE = "https://fuwu.1213.cc/api/downloads/bot"
FIXTURE_SOURCE = "http://fixture:2000/api/downloads/bot"
RECORD = "Docker version smoke fixture"


def read_public(path: str) -> bytes:
    request = Request(
        f"{PUBLIC_SOURCE}/{path}", headers={"User-Agent": "Telegram-TRON-Bot-Smoke"}
    )
    with urlopen(request, timeout=15) as response:
        return response.read()


def published_release(fixture: Path) -> dict:
    index = json.loads(read_public("versions.json"))
    entry = next(item for item in index["versions"] if item["version"] == OFFICIAL)
    destination = fixture / OFFICIAL
    destination.mkdir()
    payload = read_public(f"{OFFICIAL}/manifest.json")
    if hashlib.sha256(payload).hexdigest() != entry["manifestSha256"]:
        raise RuntimeError(
            "Official manifest digest differs from the public version listing."
        )
    (destination / "manifest.json").write_bytes(payload)
    manifest = json.loads(payload)
    asset = manifest["assets"]["python"]
    for item in (asset, manifest["checksums"]):
        body = read_public(f"{OFFICIAL}/{item['name']}")
        if hashlib.sha256(body).hexdigest() != item["sha256"]:
            raise RuntimeError("Official file digest differs from the manifest.")
        (destination / item["name"]).write_bytes(body)
    return entry


def candidate_release(
    temporary: Path,
    fixture: Path,
    frontend_dist: Path,
    version: str,
    *,
    broken_migration: bool = False,
) -> dict:
    source = temporary / f"source-{version}"
    source.mkdir()
    tracked_paths = (
        subprocess.check_output(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=ROOT,
        )
        .decode()
        .split("\0")
    )
    for relative in sorted(set(filter(None, tracked_paths))):
        path = PurePosixPath(relative)
        included = relative in REQUIRED_FILES or (
            path.parts[0] in RUNTIME_ROOTS and path.suffix == ".py"
        )
        if not included or "tests" in path.parts or path.name.startswith("test_"):
            continue
        original = ROOT / relative
        if original.is_symlink():
            raise RuntimeError("Candidate runtime contains a symbolic link.")
        if original.is_file():
            validate_path(path)
            target = source / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(original, target)

    project = source / "pyproject.toml"
    definition = project.read_text()
    package = tomllib.loads(definition)["project"]
    project.write_text(
        definition.replace(
            f'version = "{package["version"]}"', f'version = "{version}"', 1
        )
    )
    lock = source / "uv.lock"
    old_entry = f'name = "{package["name"]}"\nversion = "{package["version"]}"'
    lock_content = lock.read_text()
    if lock_content.count(old_entry) != 1:
        raise RuntimeError("Could not identify the local project entry in uv.lock.")
    lock.write_text(
        lock_content.replace(
            old_entry, f'name = "{package["name"]}"\nversion = "{version}"'
        )
    )
    if broken_migration:
        write_broken_migration(source / "botcore/migrations")

    git = ["git", "-C", str(source), "-c", "core.hooksPath=/dev/null"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run(
        [
            *git,
            "-c",
            "user.name=Smoke fixture",
            "-c",
            "user.email=smoke@example.invalid",
            "-c",
            "commit.gpgSign=false",
            "commit",
            "-qm",
            "Build isolated smoke fixture",
        ],
        check=True,
    )
    revision = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    destination = fixture / version
    manifest = build_release(
        repository=source,
        version=version,
        revision=revision,
        output=destination,
        frontend_dist=frontend_dist,
    )
    manifest["assets"]["python"] = asset = manifest["assets"]["python"][0]
    prefix = f"releases/bot/v{version}"
    asset["key"] = f"{prefix}/{asset.pop('path')}"
    manifest["checksums"]["key"] = f"{prefix}/SHA256SUMS"
    manifest["verifiedAt"] = manifest["publishedAt"]
    payload = json.dumps(manifest).encode()
    (destination / "manifest.json").write_bytes(payload)
    entry = {
        key: manifest[key]
        for key in ("version", "releaseId", "revision", "tag", "publishedAt")
    }
    return {
        **entry,
        "manifestKey": f"{prefix}/manifest.json",
        "manifestSha256": hashlib.sha256(payload).hexdigest(),
    }


def write_broken_migration(directory: Path) -> None:
    previous = max(directory.glob("[0-9]*.py")).stem
    number = int(previous.split("_", 1)[0]) + 1
    (directory / f"{number:04d}_smoke_failure.py").write_text(
        textwrap.dedent(f"""\
        from django.db import migrations


        def modify_existing_record(apps, schema_editor):
            bot = apps.get_model("botcore", "TelegramBot")
            bot.objects.filter(name={RECORD!r}).update(name="Must be restored")


        def fail(apps, schema_editor):
            raise RuntimeError("Deliberate isolated smoke test failure")


        class Migration(migrations.Migration):
            atomic = False
            dependencies = [("botcore", {previous!r})]
            operations = [
                migrations.RunPython(modify_existing_record),
                migrations.RunPython(fail),
            ]
        """)
    )


def publish_index(fixture: Path, releases: list[dict]) -> None:
    stable = fixture / "stable"
    stable.mkdir(exist_ok=True)
    common = {"channel": "stable", "project": "bot", "schemaVersion": 1}
    (fixture / "versions.json").write_text(json.dumps({**common, "versions": releases}))
    latest = {
        **common,
        **releases[0],
        "immutable": True,
        "verificationSource": "heyue-release-storage",
    }
    pending = stable / "latest.pending"
    pending.write_text(json.dumps(latest))
    pending.replace(stable / "latest.json")


def wait_for_version(base: str, version: str) -> None:
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        try:
            with urlopen(f"{base}/deployment-health/", timeout=3) as response:
                status = json.load(response)
                if status.get("version") == version and status.get("status") == "ok":
                    return
        except (OSError, ValueError):
            pass
        time.sleep(1)
    raise RuntimeError(f"Docker did not report a healthy version {version}.")


def smoke(port: int, frontend_dist: Path, chrome: str) -> None:
    base = f"http://127.0.0.1:{port}"
    project = f"bot-release-smoke-{secrets.token_hex(6)}"
    env = {
        **os.environ,
        "BOT_HTTP_PORT": str(port),
        "BOT_INITIAL_VERSION": OFFICIAL,
        "BOT_RELEASE_URL": PUBLIC_SOURCE,
        "BOT_SECRET_KEY": secrets.token_urlsafe(48),
        "BOT_ALLOWED_HOSTS": "",
        "BOT_SMOKE_RECORD": RECORD,
        "CONFIG_ENCRYPTION_KEY": secrets.token_urlsafe(48),
        "DJANGO_SUPERUSER_USERNAME": "smoke-admin",
        "DJANGO_SUPERUSER_EMAIL": "smoke@example.invalid",
        "DJANGO_SUPERUSER_PASSWORD": secrets.token_urlsafe(24),
        "ENABLE_TELEGRAM_NETWORK": "0",
        "ENABLE_TELEGRAM_ACCOUNT_NETWORK": "0",
        "ENABLE_TRON_NETWORK": "0",
        "BOT_SMOKE_CHROME": chrome,
    }
    run = partial(subprocess.run, cwd=ROOT, env=env, check=True)
    command = [
        "docker",
        "compose",
        "--env-file",
        "/dev/null",
        "-p",
        project,
        "-f",
        "compose.yml",
    ]
    with tempfile.TemporaryDirectory(prefix="bot-release-smoke-") as temporary_dir:
        temporary = Path(temporary_dir)
        served = temporary / "www"
        fixture = served / "api/downloads/bot"
        fixture.mkdir(parents=True)
        published = published_release(fixture)
        candidate = candidate_release(temporary, fixture, frontend_dist, CANDIDATE)
        corrupt = candidate_release(temporary, fixture, frontend_dist, CORRUPT)
        broken = candidate_release(
            temporary, fixture, frontend_dist, BROKEN, broken_migration=True
        )
        corrupted_bundle = fixture / CORRUPT / f"bot-python-{CORRUPT}.tar.gz"
        corrupted_bundle.write_bytes(b"invalid fixture")
        publish_index(fixture, [candidate, published])
        override = temporary / "fixture.json"
        override.write_text(
            json.dumps(
                {
                    "services": {
                        "fixture": {
                            "image": "python:3.12-slim",
                            "command": [
                                "python",
                                "-m",
                                "http.server",
                                "2000",
                                "--directory",
                                "/www",
                            ],
                            "volumes": [f"{served}:/www:ro"],
                        }
                    }
                }
            )
        )
        compose = [*command, "-f", str(override)]
        try:
            # The first installation fetches the actual immutable public archive.
            run([*command, "up", "-d", "--build", "bot"])
            wait_for_version(base, OFFICIAL)
            print(f"Official Fuwu v{OFFICIAL} is running.", flush=True)
            manage = [*command, "exec", "-T"]
            run(
                [
                    *manage,
                    "-e",
                    "DJANGO_SUPERUSER_USERNAME",
                    "-e",
                    "DJANGO_SUPERUSER_EMAIL",
                    "-e",
                    "DJANGO_SUPERUSER_PASSWORD",
                    "bot",
                    "python",
                    "-m",
                    "bot_deploy",
                    "manage",
                    "createsuperuser",
                    "--noinput",
                ],
            )
            run(
                [
                    *manage,
                    "bot",
                    "python",
                    "-m",
                    "bot_deploy",
                    "manage",
                    "shell",
                    "-c",
                    f"from botcore.models import TelegramBot; TelegramBot.objects.create(name={RECORD!r}, enabled=False)",
                ],
            )
            # Recreate the service against the private fixture, retaining the installed volume.
            env["BOT_RELEASE_URL"] = FIXTURE_SOURCE
            run([*compose, "up", "-d", "--no-build", "fixture", "bot"])
            wait_for_version(base, OFFICIAL)
            browser = [
                "node",
                str(Path(__file__).with_name("docker_smoke_browser.mjs")),
                base,
                OFFICIAL,
            ]
            run([*browser, CANDIDATE, "switch"], timeout=240)
            publish_index(fixture, [corrupt, candidate, published])
            run([*browser, CORRUPT, "corrupt"], timeout=240)
            publish_index(fixture, [broken, candidate, published])
            run([*browser, BROKEN, "migration"], timeout=240)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            run([*compose, "logs", "--tail", "100", "bot"], check=False)
            raise
        finally:
            run([*compose, "down", "--volumes", "--remove-orphans", "--rmi", "local"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, type=int, choices=range(2000, 2021))
    parser.add_argument(
        "--frontend-dist", type=Path, default=ROOT / "frontend/apps/web-antd/dist"
    )
    parser.add_argument(
        "--chrome",
        default="",
        help="Chrome path when Playwright Chromium is unavailable",
    )
    args = parser.parse_args()
    smoke(args.port, args.frontend_dist.resolve(), args.chrome)


if __name__ == "__main__":
    main()
