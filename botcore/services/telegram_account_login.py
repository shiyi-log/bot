from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from django.db import IntegrityError, OperationalError, connection, transaction
from django.db.models import F
from django.utils import timezone

from botcore.models import TelegramLoginAccount
from botcore.modules import module_snapshot
from botcore.services import telegram_accounts
from botcore.services.telegram_accounts import LoginResult, TelegramAccountError, TelegramUserInfo


LOGIN_ATTEMPT_TTL = timedelta(minutes=2)
INVALID_LOGIN_RESULT = "Telegram 返回了无效的登录结果，请重试。"
Status = TelegramLoginAccount.Status


@dataclass(frozen=True)
class LoginStep:
    account: TelegramLoginAccount
    next_step: Literal["code", "password", "complete"]


@dataclass(frozen=True)
class _AttemptSnapshot:
    status: str
    phone_code_hash: str = field(repr=False)
    session_string: str = field(repr=False)
    updated_at: datetime

    @classmethod
    def from_account(cls, account: TelegramLoginAccount) -> _AttemptSnapshot:
        return cls(
            status=account.status,
            phone_code_hash=account.phone_code_hash_plain,
            session_string=account.session_string_plain,
            updated_at=account.updated_at,
        )


@module_snapshot()
def start_login(phone: str, label: str) -> LoginStep:
    """预检和发码使用同一份开关快照，避免预留登录尝试后因开关变化而覆盖原会话状态。"""
    telegram_accounts.validate_runtime_configuration()
    account_id, attempt_id = _begin_login_attempt(phone, label)

    try:
        result = telegram_accounts.send_login_code(phone)
    except TelegramAccountError as exc:
        with _account_write():
            account = _lock_started_attempt(account_id, attempt_id)
            account.status = Status.ERROR
            account.login_attempt_id = ""
            account.login_attempt_started_at = None
            account.last_error = safe_error_message(exc.message)
            account.save(update_fields=[
                "status",
                "login_attempt_id",
                "login_attempt_started_at",
                "last_error",
                "updated_at",
            ])
        raise

    with _account_write():
        account = _lock_started_attempt(account_id, attempt_id)
        account.phone = result.phone
        account.phone_code_hash = result.phone_code_hash
        account.session_string = result.session_string
        account.status = Status.CODE_SENT
        account.login_attempt_id = ""
        account.login_attempt_started_at = None
        account.last_error = ""
        account.save()
    return LoginStep(account, "code")


def submit_code(account: TelegramLoginAccount, code: str) -> LoginStep:
    """Apply a verification code to the currently active attempt."""
    _require_state(account, Status.CODE_SENT)
    attempt = _AttemptSnapshot.from_account(account)
    if not attempt.phone_code_hash or not attempt.session_string:
        raise TelegramAccountError("登录状态不完整，请重新发送验证码。", code="login_incomplete")

    try:
        result = telegram_accounts.sign_in_with_code(
            account.phone,
            code,
            attempt.phone_code_hash,
            attempt.session_string,
        )
    except TelegramAccountError as exc:
        _record_attempt_error(account.pk, attempt, exc)
        raise

    return _finish_login(account.pk, attempt, result)


def submit_password(account: TelegramLoginAccount, password: str) -> LoginStep:
    """Apply a two-step verification password to the currently active attempt."""
    _require_state(account, Status.PASSWORD_REQUIRED)
    attempt = _AttemptSnapshot.from_account(account)
    _require_session(attempt)

    try:
        result = telegram_accounts.sign_in_with_password(password, attempt.session_string)
    except TelegramAccountError as exc:
        _record_attempt_error(account.pk, attempt, exc)
        raise

    return _finish_login(account.pk, attempt, result)


def check_account(account: TelegramLoginAccount) -> TelegramLoginAccount:
    """Refresh only an authorized local session, guarded against concurrent login."""
    _require_state(account, Status.LOGGED_IN)
    attempt = _AttemptSnapshot.from_account(account)
    _require_session(attempt)

    try:
        result = telegram_accounts.check_session(attempt.session_string)
    except TelegramAccountError as exc:
        if exc.code != "session_unauthorized":
            _record_attempt_error(account.pk, attempt, exc)
            raise
        with _account_write():
            locked = _lock_matching_attempt(account.pk, attempt)
            locked.status = Status.SESSION_EXPIRED
            locked.last_error = safe_error_message(exc.message)
            locked.last_checked_at = timezone.now()
            locked.save(update_fields=["status", "last_error", "last_checked_at", "updated_at"])
        return locked

    with _account_write():
        locked = _lock_matching_attempt(account.pk, attempt)
        locked.last_error = ""
        if result.authorized and result.user is not None:
            _complete_login(locked, result.user)
        else:
            locked.status = Status.SESSION_EXPIRED
            locked.last_checked_at = timezone.now()
        locked.save()
    return locked


def safe_error_message(message: str) -> str:
    """Keep an already public account error on one line and within its API limit."""
    return " ".join(message.split())[:500]


@contextmanager
def _account_write() -> Iterator[None]:
    try:
        with transaction.atomic():
            yield
    except OperationalError as exc:
        message = str(exc).lower()
        error_code = exc.args[0] if exc.args else None
        # MySQL 用错误码区分行锁等待超时和已回滚的死锁事务。
        if error_code in (1205, 1213) or "locked" in message or "busy" in message:
            raise TelegramAccountError(
                "账号状态正被其他请求更新，请稍后重试。",
                code="database_busy",
            ) from None
        raise


def _begin_login_attempt(phone: str, label: str) -> tuple[int, str]:
    with _account_write():
        account = TelegramLoginAccount.objects.select_for_update().filter(phone=phone).first()
        if account is None:
            try:
                with transaction.atomic():
                    account = TelegramLoginAccount.objects.create(phone=phone, label=label or phone)
            except IntegrityError:
                account = TelegramLoginAccount.objects.select_for_update().get(phone=phone)

        now = timezone.now()
        if (
            account.status == Status.PENDING
            and account.login_attempt_id
            and account.login_attempt_started_at is not None
            and account.login_attempt_started_at >= now - LOGIN_ATTEMPT_TTL
        ):
            raise _attempt_conflict()

        attempt_id = uuid.uuid4().hex
        if label:
            account.label = label
        account.status = Status.PENDING
        account.login_attempt_id = attempt_id
        account.login_attempt_started_at = now
        account.last_error = ""
        account.save(update_fields=[
            "label",
            "status",
            "login_attempt_id",
            "login_attempt_started_at",
            "last_error",
            "updated_at",
        ])
    return account.pk, attempt_id


def _lock_started_attempt(account_id: int, attempt_id: str) -> TelegramLoginAccount:
    account = _lock_account(account_id)
    if account is None or account.login_attempt_id != attempt_id:
        raise _attempt_conflict()
    return account


def _lock_matching_attempt(account_id: int, attempt: _AttemptSnapshot) -> TelegramLoginAccount:
    account = _lock_account(account_id)
    if account is None or _AttemptSnapshot.from_account(account) != attempt:
        raise _attempt_conflict()
    return account


def _lock_account(account_id: int) -> TelegramLoginAccount | None:
    selected = TelegramLoginAccount.objects.filter(pk=account_id)
    if connection.vendor == "sqlite":
        # SQLite has no row lock. Reserve the writer before reading the compare-and-set state.
        selected.update(status=F("status"))
    return selected.select_for_update().first()


def _attempt_conflict() -> TelegramAccountError:
    return TelegramAccountError("账号状态已更新，请刷新后重试。", code="attempt_conflict")


def _require_state(account: TelegramLoginAccount, expected: Status) -> None:
    if account.status != expected:
        raise TelegramAccountError(f"账号状态不匹配，需要 {expected} 状态。", code="state_mismatch")


def _require_session(attempt: _AttemptSnapshot) -> None:
    if not attempt.session_string:
        raise TelegramAccountError("登录会话不存在，请重新登录。", code="session_missing")


def _record_attempt_error(account_id: int, attempt: _AttemptSnapshot, error: TelegramAccountError) -> None:
    # 站点开关和凭据配置错误不属于账号，不覆盖续登或会话的上次检查结果。
    if error.code in {"network_disabled", "credentials_missing", "invalid_api_id"}:
        return
    with _account_write():
        account = _lock_matching_attempt(account_id, attempt)
        # 保持更新时间不变，让并发成功的请求仍可写回。
        account.last_error = safe_error_message(error.message)
        account.save(update_fields=["last_error"])


def _finish_login(account_id: int, attempt: _AttemptSnapshot, result: LoginResult) -> LoginStep:
    with _account_write():
        account = _lock_matching_attempt(account_id, attempt)
        if result.requires_password and attempt.status == Status.CODE_SENT:
            account.session_string = result.session_string
            account.phone_code_hash = ""
            account.last_error = ""
            account.status = Status.PASSWORD_REQUIRED
            account.save()
            return LoginStep(account, "password")
        if not result.requires_password and result.user is not None:
            account.session_string = result.session_string
            account.phone_code_hash = ""
            account.last_error = ""
            _complete_login(account, result.user)
            account.save()
            return LoginStep(account, "complete")
        account.last_error = INVALID_LOGIN_RESULT
        account.save(update_fields=["last_error"])
    raise TelegramAccountError(INVALID_LOGIN_RESULT, code="invalid_login_result")


def _complete_login(account: TelegramLoginAccount, user: TelegramUserInfo) -> None:
    account.telegram_id = user.telegram_id
    account.username = user.username
    account.first_name = user.first_name
    account.last_name = user.last_name
    account.status = Status.LOGGED_IN
    account.last_checked_at = timezone.now()
