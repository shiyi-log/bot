"""Persist the installed release pointer and serialize operator requests."""

from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

VERSION_PATTERN = r"[0-9]\.[0-9]\.[0-9]"
TRANSITIONS = {
    "queued": {"preparing", "failed"},
    "preparing": {"switching", "failed"},
    "switching": {"succeeded", "failed"},
    "succeeded": set(),
    "failed": set(),
}
TERMINAL_STATUSES = {"succeeded", "failed"}


class StateError(RuntimeError):
    """A safe description of an invalid request or unavailable update state."""


@dataclass(frozen=True)
class Job:
    id: str
    action: str
    source_version: str
    target_version: str
    status: str
    message: str = ""


def _valid_version(version: object) -> bool:
    return isinstance(version, str) and re.fullmatch(VERSION_PATTERN, version) is not None


def _valid_direction(action: str, source: str, target: str) -> bool:
    # Single-digit version components sort in the same order as numeric tuples.
    return (action == "upgrade" and target > source) or (action == "rollback" and target < source)


def sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class State:
    """Store one durable job and share it across the web and updater processes."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.releases = root / "releases"
        self.data = root / "data"
        self.backups = root / "backups"
        self.current = root / "current"
        self.database = self.data / "db.sqlite3"
        self._job_path = root / "job.json"
        self._journal_path = root / "journal.json"
        self._previous_path = root / "previous.json"

    def initialize(self) -> None:
        """Create the managed directories before the supervisor starts."""
        try:
            for directory in (self.root, self.releases, self.data, self.backups):
                directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                if directory.is_symlink():
                    raise StateError("更新目录配置无效。")
            sync_directory(self.root)
        except OSError:
            raise StateError("无法初始化更新目录。") from None

    @contextmanager
    def _lock(self, *, wait: bool = True) -> Iterator[None]:
        try:
            descriptor = os.open(self.root / ".state.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise StateError("正在切换版本或交接托管镜像，请稍后再试。") from None
                yield
            finally:
                os.close(descriptor)
        except OSError:
            raise StateError("无法保存更新状态。") from None

    @contextmanager
    def reserve_handoff(self, version: str) -> Iterator[None]:
        """临时 Web 存活时禁止并发提交版本任务，查询状态和业务写入照常。"""
        with self._lock(wait=False):
            job = self.job()
            if self.current_version() != version or self.journal() is not None or (
                job is not None and job.status not in TERMINAL_STATUSES
            ):
                raise StateError("当前版本或任务状态不允许交接镜像。")
            yield

    def _release_dir(self, version: str) -> Path:
        if not _valid_version(version):
            raise StateError("版本号格式无效。")
        directory = self.releases / version
        if self.releases.is_symlink() or directory.is_symlink() or not directory.is_dir():
            raise StateError("本地版本目录不可用。")
        return directory

    def current_version(self) -> str | None:
        """Read the installed version from the managed relative symlink."""
        try:
            target = os.readlink(self.current)
        except FileNotFoundError:
            return None
        except OSError:
            raise StateError("当前版本指针无效。") from None
        match = re.fullmatch(rf"releases/({VERSION_PATTERN})", target)
        if match is None:
            raise StateError("当前版本指针无效。")
        version = match[1]
        self._release_dir(version)
        return version

    def activate(self, version: str) -> None:
        """Replace the current pointer with an atomic same-directory rename."""
        with self._lock():
            self.current_version()
            directory = self._release_dir(version)
            temporary = self.root / f".current-{uuid4().hex}"
            try:
                temporary.symlink_to(directory.relative_to(self.root), target_is_directory=True)
                temporary.replace(self.current)
                sync_directory(self.root)
            finally:
                temporary.unlink(missing_ok=True)

    def _read_document(self, path: Path) -> dict[str, object] | None:
        try:
            document = json.loads(path.read_bytes())
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise StateError("无法读取更新状态。") from None
        if not isinstance(document, dict):
            raise StateError("更新状态格式无效。")
        return document

    def _write_document(self, path: Path, document: dict[str, object]) -> None:
        content = json.dumps(document, ensure_ascii=False).encode("utf-8") + b"\n"
        with NamedTemporaryFile(dir=self.root, prefix=f".{path.stem}-", delete=False) as output:
            temporary = Path(output.name)
            try:
                output.write(content)
                output.flush()
                os.fsync(output.fileno())
                temporary.replace(path)
                sync_directory(self.root)
            finally:
                temporary.unlink(missing_ok=True)

    def job(self) -> Job | None:
        """Return the most recent request and its persisted status."""
        document = self._read_document(self._job_path)
        if document is None:
            return None
        try:
            job = Job(**document)
        except TypeError:
            raise StateError("更新任务格式无效。") from None
        if (
            not isinstance(job.id, str)
            or re.fullmatch(r"[0-9a-f]{32}", job.id) is None
            or not _valid_version(job.source_version)
            or not _valid_version(job.target_version)
            or not _valid_direction(job.action, job.source_version, job.target_version)
            or not isinstance(job.status, str)
            or job.status not in TRANSITIONS
            or not isinstance(job.message, str)
        ):
            raise StateError("更新任务格式无效。")
        return job

    def _stored_previous(self, current: str) -> str:
        try:
            info = self._previous_path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > 1024:
                return ""
            pair = self._read_document(self._previous_path)
        except (OSError, StateError, RecursionError):
            return ""
        if not pair or pair.get("current") != current:
            return ""
        previous = pair.get("previous")
        return previous if _valid_version(previous) and previous != current else ""

    def previous_version(self) -> str:
        """只为当前安装版本恢复上一代静态资源，兼容旧安装和写入中断。"""
        current = self.current_version()
        if not current:
            return ""
        job = self.job()
        if job and job.status == "succeeded" and job.target_version == current:
            return job.source_version
        return self._stored_previous(current)

    def _remember_previous(self, job: Job) -> None:
        # 任务终态已持久化。辅助文件写入失败不能中断服务，下次覆盖任务前再补写。
        try:
            self._write_document(
                self._previous_path, {"current": job.target_version, "previous": job.source_version},
            )
        except OSError as error:
            logging.getLogger(__name__).warning(
                "bot.previous_release_unavailable error_type=%s 无法保存上一代静态资源版本。",
                type(error).__name__,
            )

    def enqueue(self, action: str, source_version: str, target_version: str) -> Job:
        """Accept a request only against the current version and an idle updater."""
        if not (_valid_version(source_version) and _valid_version(target_version)):
            raise StateError("版本号格式无效。")
        if not _valid_direction(action, source_version, target_version):
            raise StateError("目标版本与操作方向不符。")
        with self._lock(wait=False):
            if self.current_version() != source_version:
                raise StateError("当前版本已变化，请刷新后重试。")
            existing = self.job()
            if (existing is not None and existing.status not in TERMINAL_STATUSES) or self.journal() is not None:
                raise StateError("已有更新任务正在处理。")
            if (
                existing and existing.status == "succeeded" and existing.target_version == source_version
                and self._stored_previous(source_version) != existing.source_version
            ):
                self._remember_previous(existing)
            job = Job(uuid4().hex, action, source_version, target_version, "queued")
            self._write_document(self._job_path, asdict(job))
            return job

    def mark(self, job: Job, status: str, message: str = "") -> Job:
        """Set a valid next status for the still-current job."""
        with self._lock():
            existing = self.job()
            if existing is None or job.id != existing.id:
                raise StateError("更新任务已变化。")
            if status != existing.status and status not in TRANSITIONS[existing.status]:
                raise StateError("更新任务状态转换无效。")
            if status == "succeeded" and self.current_version() != existing.target_version:
                raise StateError("当前版本尚未切换到目标版本。")
            updated = replace(existing, status=status, message=message)
            self._write_document(self._job_path, asdict(updated))
            if status == "succeeded":
                self._remember_previous(updated)
            return updated

    def journal(self) -> dict[str, object] | None:
        """Read the supervisor's recovery journal."""
        return self._read_document(self._journal_path)

    def write_journal(self, document: dict[str, object]) -> None:
        """Persist the supervisor's recovery journal before changing the runtime."""
        with self._lock():
            self._write_document(self._journal_path, document)

    def clear_journal(self) -> None:
        """Clear the recovery journal after the runtime is consistent."""
        with self._lock():
            self._journal_path.unlink(missing_ok=True)
            sync_directory(self.root)
