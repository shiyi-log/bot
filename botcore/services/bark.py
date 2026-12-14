"""将一次个人监控提醒发送到 Bark 官方服务，重试由投递任务负责。"""

import json
import re
from contextlib import closing
from http.client import HTTPException, HTTPSConnection


_DEVICE_KEY = re.compile(r"[a-zA-Z0-9_-]{8,128}")
_OFFICIAL_LINK = re.compile(r"(?ai:https://api\.day\.app/)([^/?#]+)(?:[/?#][^\s\\\x00-\x1f\x7f]*)?")
_MAX_RESPONSE_BYTES = 8192


class BarkError(Exception):
    """只向调用者传递固定错误码和重试建议，不传递设备密钥或响应原文。"""

    def __init__(self, code: str, *, retryable: bool) -> None:
        self.code = code
        self.retryable = retryable
        super().__init__(code)


def parse_device_key(value: str) -> str:
    """支持裸密钥和 Bark 复制的官方链接，仅提取首个路径段。"""
    value = value.strip() if isinstance(value, str) else ""
    link = _OFFICIAL_LINK.fullmatch(value)
    key = link[1] if link else value
    if not _DEVICE_KEY.fullmatch(key):
        raise ValueError("请输入有效的 Bark 设备密钥或官方推送链接。")
    return key


def _check_status(code: int) -> None:
    if code == 429:
        raise BarkError("rate_limited", retryable=True)
    if code in (408, 425) or 500 <= code < 600:
        raise BarkError("unavailable", retryable=True)
    if code != 200:
        raise BarkError("rejected", retryable=False)


def send_bark(*, device_key: str, title: str, body: str, group: str) -> None:
    """单次请求仅向一个设备推送，HTTP 和业务码均需为 200。"""
    if not isinstance(device_key, str) or not _DEVICE_KEY.fullmatch(device_key):
        raise BarkError("invalid_key", retryable=False)
    if not all(isinstance(field, str) for field in (title, body, group)):
        raise BarkError("rejected", retryable=False)
    try:
        data = json.dumps({
            "device_key": device_key, "title": title, "body": body, "group": group,
        }, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:
        raise BarkError("rejected", retryable=False) from None

    try:
        # 固定主机和路径，不跟随重定向，密钥仅进入请求体。
        with closing(HTTPSConnection("api.day.app", timeout=5)) as connection:
            connection.request("POST", "/push", body=data, headers={"Content-Type": "application/json"})
            with connection.getresponse() as response:
                _check_status(response.status)
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
    except (OSError, HTTPException):
        raise BarkError("network_error", retryable=True) from None

    if len(raw) > _MAX_RESPONSE_BYTES:
        raise BarkError("invalid_response", retryable=True)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise BarkError("invalid_response", retryable=True) from None
    if not isinstance(payload, dict) or type(payload.get("code")) is not int:
        raise BarkError("invalid_response", retryable=True)
    _check_status(payload["code"])
