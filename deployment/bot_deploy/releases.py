"""Read and verify Bot's immutable Python releases from Fuwu."""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import shutil
import tarfile
import tempfile
import tomllib
import zlib
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from typing import BinaryIO
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

DEFAULT_RELEASE_URL = "https://fuwu.ylwg.me/api/downloads/bot"
RELEASE_REPOSITORY = "shiyi-work/bot"
LAST_PERSONAL_VERSION = "2.6.6"
# 仅兼容切换前已存入 Fuwu 的历史清单。摘要覆盖原仓库、提交、版本及制品信息。
LEGACY_MANIFEST_SHA256 = {
    "2.6.0": "97b94b7f75bfc3a8694abb9247cc8f166c567a9b1a73965e6d2c104b1ed66f94",
    "2.6.1": "6a204044382603e8598c43711a69ff1ce7eb1b00d1d74c9446f0e2e39477825d",
    "2.6.2": "a75a55328889901aff85e8ea4c54bf199f2eb813378a720832f96eef50bd57bb",
    "2.6.3": "91166a810f712c7f1a53daace2d3ef27bc93cf795873535fe596b6fd71959a07",
    "2.6.4": "f0eda4c79be3d38ec47df6200e0ecf287600b7d0d484827e5c7a3bcd4cfc956c",
    "2.6.5": "dd6ba20dfb3912ef89c95f0a803e31cca7066640e745dbee77e39bdb485fc8a7",
    "2.6.6": "5613002566bea59fb571092f144768f2373b0fb4bc19dd5b92c8724a06491815",
}
VERSION = re.compile(r"[0-9]\.[0-9]\.[0-9]")
REVISION = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")
PATH_PART = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.@+-]*")
VERIFICATION_SOURCE = "heyue-release-storage"
MAX_CATALOG_BYTES = 256 * 1024
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_TAR_BYTES = 128 * 1024 * 1024
MAX_MEMBERS = 4096
CHUNK_BYTES = 1024 * 1024
RELEASE_ROOT_FILES = {"manage.py", "pyproject.toml", "uv.lock", "README.md", "LICENSE"}
PYTHON_ROOTS = {"botcore", "config"}
# 兼容已发布的旧版制品，仍然只允许这一份后台模板。
LEGACY_REVIEW_TEMPLATE = "botcore/templates/admin/botcore/shoprechargerequest/review.html"
REQUIRED_FILES = RELEASE_ROOT_FILES | {
    "botcore/__init__.py",
    "botcore/migrations/__init__.py",
    "config/__init__.py",
    "config/settings.py",
    "frontend-dist/LICENSE",
    "frontend-dist/index.html",
}
FRONTEND_SUFFIXES = {
    ".html",
    ".css",
    ".js",
    ".mjs",
    ".json",
    ".txt",
    ".wasm",
    ".ico",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".avif",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
}


class ReleaseError(Exception):
    """A Bot release cannot be read, verified, or unpacked."""


@dataclass(frozen=True, slots=True)
class Release:
    """Identity of a release in Fuwu's stable catalog."""

    version: str
    revision: str
    manifest_sha256: str


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _validate_url(base_url: str) -> str:
    try:
        url = urlsplit(base_url)
        port = url.port
    except ValueError:
        raise ReleaseError("发行源地址无效。") from None
    parts = url.path.strip("/").split("/") if url.path.strip("/") else []
    if (
        url.scheme not in {"http", "https"}
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or port == 0
        or any(character in base_url for character in "\\?#")
        or any(not 33 <= ord(character) <= 126 for character in base_url)
        or any(not PATH_PART.fullmatch(part) or part.endswith(".") for part in parts)
    ):
        raise ReleaseError("发行源地址无效。")
    return base_url.rstrip("/")


def _release_repository(version: str, digest: str) -> str:
    # 版本号已限定为三个单数字分量，历史版本不能换用新的组织清单。
    if version > LAST_PERSONAL_VERSION:
        return RELEASE_REPOSITORY
    if LEGACY_MANIFEST_SHA256.get(version) != digest:
        raise ReleaseError("历史清单与发行迁移记录不一致。")
    return "shiyi-log/bot"


def _catalog_release(entry: object) -> Release:
    if not isinstance(entry, dict):
        raise ReleaseError("发行目录格式无效。")
    version = entry.get("version")
    revision = entry.get("revision")
    digest = entry.get("manifestSha256")
    if (
        not isinstance(version, str)
        or not VERSION.fullmatch(version)
        or not isinstance(revision, str)
        or not REVISION.fullmatch(revision)
        or not isinstance(digest, str)
        or not SHA256.fullmatch(digest)
        or entry.get("tag") != f"v{version}"
        or entry.get("releaseId") != f"bot-v{version}"
        or entry.get("manifestKey") != f"releases/bot/v{version}/manifest.json"
    ):
        raise ReleaseError("发行目录版本记录无效。")
    _release_repository(version, digest)
    return Release(version, revision, digest)


def _stable_schema(document: dict) -> bool:
    return (
        type(document.get("schemaVersion")) is int
        and document["schemaVersion"] == 1
        and document.get("project") == "bot"
        and document.get("channel") == "stable"
    )


class ReleaseSource:
    """Fetch Fuwu metadata and unpack a verified runtime for deployment."""

    def __init__(self, base_url: str = DEFAULT_RELEASE_URL) -> None:
        self.base_url = _validate_url(base_url)
        self._opener = build_opener(_NoRedirects())
        self._opener.addheaders = [("User-Agent", "Telegram-TRON-Bot-Updater/1")]

    def latest(self) -> Release:
        """Read the current stable version pointer."""
        document = self._json(self._read("stable/latest.json"))
        if (
            not _stable_schema(document)
            or document.get("immutable") is not True
            or document.get("verificationSource") != VERIFICATION_SOURCE
        ):
            raise ReleaseError("最新发行指针无效。")
        return _catalog_release(document)

    def versions(self) -> list[Release]:
        """Read the stable release history, newest version first."""
        document = self._json(self._read("versions.json"))
        entries = document.get("versions")
        if not _stable_schema(document) or not isinstance(entries, list) or len(entries) > 1000:
            raise ReleaseError("发行目录格式无效。")
        releases = [_catalog_release(entry) for entry in entries]
        if len({release.version for release in releases}) != len(releases):
            raise ReleaseError("发行目录包含重复版本。")
        return sorted(releases, key=lambda release: release.version, reverse=True)

    @contextmanager
    def _open(self, path: str) -> Iterator[BinaryIO]:
        try:
            with self._opener.open(f"{self.base_url}/{path}", timeout=15) as response:
                if response.status != 200:
                    raise ReleaseError("发行源未返回完整的对象。")
                yield response
        except (OSError, HTTPException):
            raise ReleaseError("无法读取发行源。") from None

    def _read(self, path: str) -> bytes:
        with self._open(path) as response:
            body = response.read(MAX_CATALOG_BYTES + 1)
        if len(body) > MAX_CATALOG_BYTES:
            raise ReleaseError("发行元数据超出大小限制。")
        return body

    @staticmethod
    def _json(body: bytes) -> dict:
        try:
            document = json.loads(body)
        except (ValueError, RecursionError):
            raise ReleaseError("发行元数据不是有效的 JSON。") from None
        if not isinstance(document, dict):
            raise ReleaseError("发行元数据格式无效。")
        return document

    def _archive_identity(self, release: Release, name: str) -> tuple[int, str]:
        version = release.version
        body = self._read(f"{version}/manifest.json")
        if hashlib.sha256(body).hexdigest() != release.manifest_sha256:
            raise ReleaseError("发行清单的 SHA256 与发行目录不一致。")
        manifest = self._json(body)
        repository = _release_repository(version, release.manifest_sha256)
        if (
            not _stable_schema(manifest)
            or manifest.get("version") != version
            or manifest.get("tag") != f"v{version}"
            or manifest.get("revision") != release.revision
            or manifest.get("releaseId") != f"bot-v{version}"
            or manifest.get("repository") != repository
            or manifest.get("draft") is not False
            or manifest.get("prerelease") is not False
            or manifest.get("verificationSource") != VERIFICATION_SOURCE
        ):
            raise ReleaseError("发行清单身份与发行目录不一致。")
        assets = manifest.get("assets")
        asset = assets.get("python") if isinstance(assets, dict) else None
        prefix = f"releases/bot/v{version}"
        if not isinstance(asset, dict) or asset.get("key") != f"{prefix}/{name}" or asset.get("name") != name:
            raise ReleaseError("发行清单缺少 Bot Python 制品。")
        size = asset.get("size")
        digest = asset.get("sha256")
        if (
            type(size) is not int
            or not 0 < size <= MAX_ARCHIVE_BYTES
            or not isinstance(digest, str)
            or not SHA256.fullmatch(digest)
        ):
            raise ReleaseError("发行制品大小或 SHA256 格式无效。")
        checksums = manifest.get("checksums")
        if (
            not isinstance(checksums, dict)
            or checksums.get("name") != "SHA256SUMS"
            or checksums.get("key") != f"{prefix}/SHA256SUMS"
            or checksums.get("entries") != {name: digest}
        ):
            raise ReleaseError("发行清单的校验文件记录无效。")
        sums = self._read(f"{version}/SHA256SUMS")
        if sums != f"{digest}  {name}\n".encode() or hashlib.sha256(sums).hexdigest() != checksums.get("sha256"):
            raise ReleaseError("校验文件与发行清单不一致。")
        return size, digest

    def _download(self, url_path: str, archive: Path, size: int, digest: str) -> None:
        downloaded = 0
        checksum = hashlib.sha256()
        with self._open(url_path) as response, archive.open("xb") as stream:
            while chunk := response.read(min(CHUNK_BYTES, size - downloaded + 1)):
                downloaded += len(chunk)
                if downloaded > size:
                    raise ReleaseError("发行制品超过清单声明的大小。")
                checksum.update(chunk)
                stream.write(chunk)
        if downloaded != size or checksum.hexdigest() != digest:
            raise ReleaseError("发行制品大小或 SHA256 与清单不一致。")

    def materialize(self, release: Release, target: Path) -> None:
        """Verify a release and place its unpacked runtime at a new path."""
        if (
            not VERSION.fullmatch(release.version)
            or not REVISION.fullmatch(release.revision)
            or not SHA256.fullmatch(release.manifest_sha256)
        ):
            raise ReleaseError("目标发行版本记录无效。")
        if target.exists() or target.is_symlink():
            raise ReleaseError("发行解包目标已经存在。")
        name = f"bot-python-{release.version}.tar.gz"
        size, digest = self._archive_identity(release, name)
        try:
            with tempfile.TemporaryDirectory(prefix=".bot-release-", dir=target.parent) as directory:
                archive = Path(directory) / name
                self._download(f"{release.version}/{name}", archive, size, digest)
                runtime = Path(directory) / "runtime"
                runtime.mkdir()
                _unpack(archive, runtime, release.version)
                target.mkdir()
                try:
                    runtime.rename(target)
                except OSError:
                    with suppress(OSError):
                        target.rmdir()
                    raise
        except (OSError, EOFError, tarfile.TarError, ValueError, RecursionError, zlib.error):
            raise ReleaseError("无法解包 Bot 发行制品。") from None


class _BoundedTarReader:
    """Count decompressed bytes, including PAX headers and tar padding."""

    def __init__(self, stream: BinaryIO) -> None:
        self.stream = stream
        self.remaining = MAX_TAR_BYTES

    def read(self, size: int) -> bytes:
        data = self.stream.read(min(size, self.remaining + 1))
        self.remaining -= len(data)
        if self.remaining < 0:
            raise ReleaseError("发行制品超过解包大小限制。")
        return data


def _member_path(member: tarfile.TarInfo, version: str) -> tuple[str, ...]:
    root, *parts = member.name.split("/")
    if (
        root != f"bot-{version}"
        or len(member.name) > 1024
        or len(parts) > 20
        or any(not PATH_PART.fullmatch(part) or part.endswith(".") for part in parts)
        or member.sparse is not None
    ):
        raise ReleaseError("发行制品内含无效的路径。")
    if member.isdir() and member.size == 0 and (not parts or parts[0] in PYTHON_ROOTS | {"frontend-dist"}):
        return tuple(parts)
    if member.type not in {tarfile.REGTYPE, tarfile.AREGTYPE} or member.size < 0 or not parts:
        raise ReleaseError("发行制品内含不受支持的条目。")
    if len(parts) == 1 and parts[0] in RELEASE_ROOT_FILES:
        return tuple(parts)
    if len(parts) > 1 and parts[0] in PYTHON_ROOTS and parts[-1].endswith(".py"):
        return tuple(parts)
    if "/".join(parts) == LEGACY_REVIEW_TEMPLATE:
        return tuple(parts)
    if parts[0] == "frontend-dist" and (
        parts[1:] == ["LICENSE"] or Path(parts[-1]).suffix.lower() in FRONTEND_SUFFIXES
    ):
        return tuple(parts)
    raise ReleaseError("发行制品内含未声明的运行文件。")


def _unpack(archive: Path, runtime: Path, version: str) -> None:
    files = set()
    seen = set()
    with gzip.open(archive, "rb") as stream:
        bounded_stream = _BoundedTarReader(stream)
        with tarfile.open(fileobj=bounded_stream, mode="r|") as package:
            for index, member in enumerate(package):
                if index >= MAX_MEMBERS or member.size > MAX_TAR_BYTES:
                    raise ReleaseError("发行制品超过解包大小限制。")
                parts = _member_path(member, version)
                name = "/".join(parts)
                if name.casefold() in seen:
                    raise ReleaseError("发行制品内含重复的路径。")
                seen.add(name.casefold())
                destination = runtime.joinpath(*parts)
                if member.isdir():
                    destination.mkdir(parents=True, exist_ok=True)
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                source = package.extractfile(member)
                if source is None:
                    raise ReleaseError("发行制品内的文件无法读取。")
                with source, destination.open("xb") as output:
                    shutil.copyfileobj(source, output, length=CHUNK_BYTES)
                files.add(name)
        # Consume gzip's footer so a truncated compressed stream cannot pass.
        while bounded_stream.read(CHUNK_BYTES):
            pass
    if not REQUIRED_FILES <= files:
        raise ReleaseError("发行制品缺少 Bot 运行文件。")
    with (runtime / "pyproject.toml").open("rb") as pyproject:
        project = tomllib.load(pyproject).get("project")
    if not isinstance(project, dict) or project.get("version") != version:
        raise ReleaseError("发行制品中的项目版本与清单不一致。")
