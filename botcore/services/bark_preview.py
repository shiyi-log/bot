"""只访问当前 Telethon 更新，不下载附件或回查消息。"""

import re
import unicodedata

from telethon import types


# 避免将常见验证码、口令和渠道绑定命令带入第三方推送。先检查完整输入再截断。
_SENSITIVE = re.compile(
    r"验证码|驗證碼|校验码|认证码|动态码|登录码|登陆码|登入碼|密码|密碼|口令|密钥|金鑰|助记词|私钥"
    r"|password|passcode|verificationcode|logincode|securitycode|onetimecode|otp[:=]|2fa[:=]"
    r"|(?a:\b(?:otp|2fa)\b)"
    r"|api\.day\.app|/bark|/notify|t\.me/login|token[:=]"
    r"|(?<!\d)\d(?:[\s-]*\d){3,7}(?!\d)",
    re.IGNORECASE,
)
_MEDIA = (
    ("sticker", "贴纸"), ("gif", "动图"), ("video_note", "视频留言"), ("voice", "语音"),
    ("audio", "音频"), ("video", "视频"), ("photo", "图片"), ("document", "文件"),
    ("poll", "投票"), ("geo", "位置"), ("contact", "联系人"), ("dice", "骰子"),
)


def _sensitive(value: str) -> bool:
    normalized = unicodedata.normalize("NFKC", value)
    # 先保留原始分组，否则订单号和验证码可能被合并为一个超长数字串。
    if _SENSITIVE.search(normalized):
        return True
    compact = "".join(c for c in normalized if not c.isspace() and unicodedata.category(c) not in {"Cf", "Pd"})
    return bool(_SENSITIVE.search(compact))


def _protected(event) -> bool:
    media = getattr(event, "media", None)
    return (
        any(getattr(event, key, None) for key in (
            "noforwards", "has_protected_content", "ttl_period", "ttl_seconds", "fwd_from", "via_bot_id",
            "restriction_reason",
        ))
        or isinstance(media, types.MessageMediaPaidMedia)
        or bool(getattr(media, "ttl_seconds", None)) or bool(getattr(media, "spoiler", None))
        or any(isinstance(entity, types.MessageEntitySpoiler) for entity in getattr(event, "entities", None) or ())
    )


def _kind(event) -> str:
    media = getattr(event, "media", None)
    if isinstance(media, types.MessageMediaWebPage):
        return "文字"
    if isinstance(media, types.MessageMediaPhoto):
        return "图片"
    return next((label for key, label in _MEDIA if getattr(event, key, None)), "媒体" if media else "文字")


def render_preview(event, sender, mode: str) -> str:
    """空串表示降为仅时间提醒。摘要模式不读取文字或媒体说明。"""
    if mode not in {"summary", "full"} or _protected(event):
        return ""
    names = (getattr(sender, "first_name", None), getattr(sender, "last_name", None))
    name = " ".join(part for value in names if isinstance(value, str) for part in value.split())
    if _sensitive(name):
        return ""
    summary = f"发件人：{name[:128] or '未显示姓名'}\n消息类型：{_kind(event)}"
    if mode == "summary":
        return summary
    # Telethon 的 raw_text 同时适用于普通文字和媒体说明，不访问媒体内容。
    text = getattr(event, "raw_text", None)
    if text is None:
        text = getattr(event, "text", None)
    if not isinstance(text, str) or not text:
        return summary
    if _sensitive(text):
        return ""
    return f"{summary}\n{text[:1000]}"
