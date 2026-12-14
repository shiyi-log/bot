"""向本人指定的渠道发送一次私聊提醒。仅返回脱敏结果，由投递任务决定重试。"""

import json
import os
import re
import smtplib
import ssl
from contextlib import closing
from email.message import EmailMessage
from hashlib import sha256
from http.client import HTTPException, HTTPSConnection
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator, validate_email

ERROR_CODES = frozenset({
    "disabled", "invalid_target", "unavailable", "network_error", "invalid_response",
    "rate_limited", "rejected", "not_configured", "unknown_error",
})
_TARGET_MAP = {"webhook": "PRIVATE_NOTICE_WEBHOOKS", "email": "PRIVATE_NOTICE_EMAILS"}
_TIMEOUT = 5
_MAX_RESPONSE = 8192


class DeliveryError(Exception):
    """只允许有限的错误类别进入投递记录，禁止携带远端响应。"""

    def __init__(self, code: str, *, retryable: bool):
        self.code = code if code in ERROR_CODES else "unknown_error"
        self.retryable = retryable
        super().__init__(self.code)


def network_enabled(channel: str = "") -> bool:
    """绑定、入队和最终投递均检查本渠道的网络开关。"""
    return os.getenv("ENABLE_PRIVATE_NOTICE_NETWORK") == "1" and (
        channel != "bark" or os.getenv("ENABLE_BARK_NETWORK") == "1"
    )


def _mapped_target(channel: str, alias: str) -> tuple[str, str]:
    """用户只能选择预设的目标。将本次授权绑定到确切目标，避免同名配置被替换后误发。"""
    try:
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", alias):
            raise ValueError
        mapping = json.loads(os.getenv(_TARGET_MAP[channel], "{}"))
        address = mapping[alias]
        if not isinstance(address, str) or not address.isascii() or re.search(r"[\x00-\x20\x7f\\]", address):
            raise ValueError
        if channel == "webhook":
            URLValidator(schemes=["https"])(address)
            parsed = urlsplit(address)
            if parsed.username is not None or parsed.fragment or parsed.port == 0:
                raise ValueError
        else:
            validate_email(address)
    except (ValueError, TypeError, KeyError, RecursionError, ValidationError):
        raise ValueError("通知目标不可用，请核对服务端分配的绑定码。") from None
    digest = sha256(f"{channel}:{address}".encode()).hexdigest()
    return f"{alias}:{digest}", address


def normalize_target(channel: str, value: str) -> str:
    """绑定时校验输入，返回值需要整体加密保存，不可展示给用户。"""
    value = value.strip() if isinstance(value, str) else ""
    if channel in _TARGET_MAP:
        return _mapped_target(channel, value)[0]
    if channel == "pushplus" and re.fullmatch(r"[A-Za-z0-9_-]{16,128}", value):
        return value
    if channel == "bark":
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", value):
            raise ValueError("请输入 Bark 设备密钥，不要发送完整链接。")
        return value
    raise ValueError("通知渠道或令牌格式无效。")


def _check_status(code: int, *, allow_2xx: bool = False) -> None:
    if code == 429:
        raise DeliveryError("rate_limited", retryable=True)
    if code in (408, 425) or 500 <= code < 600:
        raise DeliveryError("unavailable", retryable=True)
    if code != 200 and not (allow_2xx and 200 <= code < 300):
        raise DeliveryError("rejected", retryable=False)


def _check_acceptance(channel: str, raw: bytes) -> None:
    try:
        if len(raw) > _MAX_RESPONSE:
            raise ValueError
        payload = json.loads(raw.decode())
        code = payload["code"]
        if type(code) is not int:
            raise ValueError
        if channel == "bark":
            _check_status(code)
            return
        if code == 200:
            if not isinstance(payload.get("data"), str) or not payload["data"].strip():
                raise ValueError
            return
    except (ValueError, TypeError, KeyError, RecursionError):
        raise DeliveryError("invalid_response", retryable=True) from None
    # 平台业务码 900 要求停止请求，不能按 HTTP 限流自动重试。
    if code == 500:
        raise DeliveryError("unavailable", retryable=True)
    raise DeliveryError("rejected", retryable=False)


def _post(channel: str, url: str, payload: dict[str, str]) -> None:
    # 单次直连，不跟随重定向。Webhook 地址仅来自服务端配置。
    parsed = urlsplit(url)
    path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
    with closing(HTTPSConnection(parsed.hostname, parsed.port or 443, timeout=_TIMEOUT)) as client:
        client.request(
            "POST", path, body=json.dumps(payload, ensure_ascii=False).encode(),
            headers={"Content-Type": "application/json"},
        )
        with client.getresponse() as response:
            _check_status(response.status, allow_2xx=channel != "bark")
            if channel != "webhook":
                _check_acceptance(channel, response.read(_MAX_RESPONSE + 1))


def _send_email(address: str, title: str, body: str) -> None:
    try:
        host = os.environ["PRIVATE_NOTICE_SMTP_HOST"]
        port = int(os.getenv("PRIVATE_NOTICE_SMTP_PORT", "465"))
        user = os.environ["PRIVATE_NOTICE_SMTP_USER"]
        password = os.environ["PRIVATE_NOTICE_SMTP_PASSWORD"]
        sender = os.environ["PRIVATE_NOTICE_SMTP_FROM"]
        if not all((host, user, password)) or not 0 < port < 65536 or not sender.isascii():
            raise ValueError
        validate_email(sender)
    except (KeyError, ValueError, ValidationError):
        raise DeliveryError("not_configured", retryable=False) from None
    message = EmailMessage()
    message["From"] = sender
    message["To"] = address
    message["Subject"] = title
    message.set_content(body)
    try:
        with closing(smtplib.SMTP_SSL(host, port, timeout=_TIMEOUT, context=ssl.create_default_context())) as smtp:
            smtp.login(user, password)
            smtp.send_message(message, from_addr=sender, to_addrs=[address])
    except smtplib.SMTPRecipientsRefused as exc:
        code = exc.recipients.get(address, (0,))[0]
    except smtplib.SMTPResponseException as exc:
        code = exc.smtp_code
    else:
        return
    if 400 <= code < 500:
        raise DeliveryError("unavailable", retryable=True)
    raise DeliveryError("rejected", retryable=False)


def send_notice(*, channel: str, target: str, title: str, body: str, event_id: str) -> None:
    """使用绑定时的规范化目标。请求获受理即返回，无法确认用户手机是否实际收到。"""
    if not network_enabled(channel):
        raise DeliveryError("disabled", retryable=False)
    if not all(isinstance(field, str) and field for field in (target, title, body, event_id)):
        raise DeliveryError("invalid_target", retryable=False)
    try:
        if channel in _TARGET_MAP:
            expected, address = _mapped_target(channel, target.partition(":")[0])
            if expected != target:
                raise DeliveryError("invalid_target", retryable=False)
            if channel == "webhook":
                _post(channel, address, {"event_id": event_id, "title": title, "body": body})
            else:
                _send_email(address, title, body)
        elif normalize_target(channel, target) != target:
            raise DeliveryError("invalid_target", retryable=False)
        elif channel == "bark":
            _post(channel, "https://api.day.app/push", {
                "device_key": target, "title": title, "body": body, "group": "Telegram 私聊",
            })
        elif channel == "pushplus":
            _post(channel, "https://www.pushplus.plus/send", {
                "token": target, "title": title, "content": body, "template": "txt", "channel": "wechat",
            })
        else:
            raise DeliveryError("invalid_target", retryable=False)
    except ValueError:
        raise DeliveryError("invalid_target", retryable=False) from None
    except (HTTPException, OSError):
        raise DeliveryError("network_error", retryable=True) from None
