#!/usr/bin/env python3
"""Build the Bot archive and metadata that Fuwu imports from GitHub Releases."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import tarfile
import tempfile
import tomllib


PROJECT = "bot"
REPOSITORY = "shiyi-work/bot"
VERSION_RE = re.compile(r"[0-9]\.[0-9]\.[0-9]")
REVISION_RE = re.compile(r"[0-9a-f]{40}")
PATH_PART_RE = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.@+-]*")
SENSITIVE_NAME_RE = re.compile(r"(?:secrets?|credentials?|private[-_]key|id_rsa|id_ed25519)(?:[._-]|$)")
PRIVATE_SUFFIXES = {".env", ".key", ".pem", ".p12", ".pfx", ".db", ".sqlite", ".sqlite3", ".session"}
PRIVATE_DIRECTORIES = {"__pycache__", "node_modules", "logs", "media"}
RUNTIME_ROOTS = {"botcore", "config"}
# 旧标签重建时保留其审核模板，新版只需 Python 接口和 Vben 静态资源。
LEGACY_REVIEW_TEMPLATE = "botcore/templates/admin/botcore/shoprechargerequest/review.html"
REQUIRED_FILES = {"manage.py", "pyproject.toml", "uv.lock", "README.md", "LICENSE", "frontend/LICENSE"}
REQUIRED_MODULES = {"botcore/__init__.py", "botcore/migrations/__init__.py", "config/__init__.py", "config/settings.py"}
DIST_SUFFIXES = {
    ".html", ".css", ".js", ".mjs", ".json", ".txt", ".wasm",
    ".ico", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".avif",
    ".woff", ".woff2", ".ttf", ".eot",
}


class BuildError(ValueError):
    """A release input does not meet the Bot packaging requirements."""


def git(repository: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(repository), *args],
        capture_output=True,
    )
    if result.returncode:
        raise BuildError("Could not read the requested Git commit.")
    return result.stdout


def validate_path(path: PurePosixPath) -> None:
    for part in path.parts:
        name = part.lower()
        if (
            not PATH_PART_RE.fullmatch(part)
            or part.endswith(".")
            or name in PRIVATE_DIRECTORIES
            or SENSITIVE_NAME_RE.match(name)
            or PurePosixPath(name).suffix in PRIVATE_SUFFIXES
            or ".sqlite3-" in name
            or ".session-" in name
        ):
            raise BuildError("A release input contains an unsafe or sensitive path.")


def source_files(repository: Path, revision: str) -> dict[str, tuple[bytes, int]]:
    """Read only selected files from the exact commit for the release."""
    if not REVISION_RE.fullmatch(revision):
        raise BuildError("Revision must be a complete, lowercase Git commit SHA.")
    if git(repository, "rev-parse", "--verify", revision + "^{commit}").decode().strip() != revision:
        raise BuildError("Revision must refer to a Git commit.")
    selected_paths = sorted(REQUIRED_FILES | RUNTIME_ROOTS)
    tree = git(repository, "ls-tree", "-rz", "--full-tree", revision, "--", *selected_paths)
    files = {}
    for entry in tree.split(b"\0")[:-1]:
        metadata, raw_path = entry.split(b"\t", 1)
        mode, kind, object_id = metadata.decode().split()
        path = PurePosixPath(raw_path.decode("utf-8"))
        if "tests" in path.parts or path.name.startswith("test_") or path.name == "tests.py":
            continue
        validate_path(path)
        if mode not in {"100644", "100755"} or kind != "blob":
            raise BuildError("Runtime sources cannot include symbolic links or special files.")
        if path.as_posix() in REQUIRED_FILES or path.as_posix() == LEGACY_REVIEW_TEMPLATE or (
            path.parts[0] in RUNTIME_ROOTS and path.suffix == ".py"
        ):
            files[path.as_posix()] = (git(repository, "cat-file", "blob", object_id), int(mode[-3:], 8))
    if (REQUIRED_FILES | REQUIRED_MODULES) - files.keys():
        raise BuildError("The commit is missing required Bot runtime files.")
    files["frontend-dist/LICENSE"] = files.pop("frontend/LICENSE")
    return files


def dist_files(directory: Path) -> dict[str, tuple[bytes, int]]:
    """Collect static assets from a completed Vben build."""
    if directory.is_symlink() or not directory.is_dir():
        raise BuildError("Frontend dist must be a regular directory.")
    files = {}
    pending = [directory]
    while pending:
        for candidate in pending.pop().iterdir():
            relative = PurePosixPath(candidate.relative_to(directory).as_posix())
            validate_path(relative)
            mode = candidate.lstat().st_mode
            if stat.S_ISDIR(mode):
                pending.append(candidate)
                continue
            if not stat.S_ISREG(mode):
                raise BuildError("Frontend dist cannot include symbolic links or special files.")
            if relative.as_posix() == "dist.zip":
                continue
            if candidate.suffix.lower() not in DIST_SUFFIXES:
                raise BuildError("Frontend dist contains an unsupported asset type.")
            files[f"frontend-dist/{relative}"] = (candidate.read_bytes(), 0o644)
    if not files.get("frontend-dist/index.html", (b"", 0))[0]:
        raise BuildError("Frontend dist must contain a nonempty index.html.")
    return files


def write_archive(path: Path, root: str, files: dict[str, tuple[bytes, int]]) -> None:
    with path.open("wb") as output:
        # 固定发行归档的压缩级别，避免随解释器的默认值变化。
        with gzip.GzipFile(filename="", fileobj=output, mode="wb", compresslevel=9, mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as archive:
                for name, (body, mode) in sorted(files.items()):
                    member = tarfile.TarInfo(f"{root}/{name}")
                    member.mode = mode
                    member.size = len(body)
                    archive.addfile(member, io.BytesIO(body))


def build_release(
    *, repository: Path, version: str, revision: str, output: Path, frontend_dist: Path
) -> dict[str, object]:
    """Write a reproducible archive, the Fuwu manifest and SHA256SUMS."""
    if not VERSION_RE.fullmatch(version):
        raise BuildError("Version must have three single-digit components with no v prefix.")
    if output.exists() or output.is_symlink():
        raise BuildError("The release output already exists.")
    files = source_files(repository, revision)
    try:
        project_version = tomllib.loads(files["pyproject.toml"][0].decode())["project"]["version"]
    except (KeyError, TypeError, ValueError):
        raise BuildError("The commit's pyproject.toml must declare a project version.") from None
    if project_version != version:
        raise BuildError("Version does not match the commit's pyproject.toml.")
    files.update(dist_files(frontend_dist))
    timestamp = int(git(repository, "show", "-s", "--format=%ct", revision).decode())
    published_at = datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace("+00:00", "Z")

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".bot-release-", dir=output.parent) as temporary:
        staging = Path(temporary) / "release"
        staging.mkdir()
        asset_name = f"bot-python-{version}.tar.gz"
        bundle = staging / asset_name
        write_archive(bundle, f"bot-{version}", files)
        with bundle.open("rb") as archive:
            checksum = hashlib.file_digest(archive, "sha256").hexdigest()
        sums = f"{checksum}  {asset_name}\n".encode()
        (staging / "SHA256SUMS").write_bytes(sums)
        asset = {"name": asset_name, "path": asset_name, "size": bundle.stat().st_size, "sha256": checksum}
        manifest = {
            "schemaVersion": 1,
            "project": PROJECT,
            "repository": REPOSITORY,
            "version": version,
            "tag": f"v{version}",
            "revision": revision,
            "releaseId": f"bot-v{version}",
            "publishedAt": published_at,
            "draft": False,
            "prerelease": False,
            "channel": "stable",
            "assets": {"python": [asset]},
            "checksums": {
                "name": "SHA256SUMS",
                "sha256": hashlib.sha256(sums).hexdigest(),
                "entries": {asset_name: checksum},
            },
            "verificationSource": "heyue-release-storage",
        }
        (staging / "manifest.json").write_bytes((json.dumps(manifest, indent=2) + "\n").encode())
        if output.exists() or output.is_symlink():
            raise BuildError("The release output already exists.")
        staging.rename(output)
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--frontend-dist", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--repository", type=Path, default=Path(__file__).resolve().parent.parent)
    args = parser.parse_args()
    try:
        build_release(
            repository=args.repository,
            version=args.version,
            revision=args.revision,
            output=args.output,
            frontend_dist=args.frontend_dist,
        )
    except BuildError as error:
        parser.exit(1, f"{error}\n")
    except (OSError, ValueError, OverflowError):
        parser.exit(1, "Could not read the release inputs or write the release files.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
