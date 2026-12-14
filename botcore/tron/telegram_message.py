"""地址查询与账户变化提醒共用的 Telegram 段落和实体排版。"""

from typing import Any

TELEGRAM_TEXT_LIMIT = 4096
TRONSCAN_URL = "https://tronscan.org/#"


def telegram_text_length(text: str) -> int:
    """Telegram 实体的起点与长度均按 UTF-16 代码单元计算。"""
    return len(text.encode("utf-16-le")) // 2


class TronMessage:
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.entities: list[dict[str, Any]] = []
        self.offset = 0

    def append(self, text: str, style: str = "", *, url: str = "") -> None:
        length = telegram_text_length(text)
        if style:
            entity = {"type": style, "offset": self.offset, "length": length}
            if url:
                entity["url"] = url
            self.entities.append(entity)
        self.parts.append(text)
        self.offset += length

    def paragraph(self, text: str, style: str = "") -> None:
        if self.offset:
            self.append("\n\n")
        self.append(text, style)

    def address(self, label: str, value: str, *, blank_line: bool = False) -> None:
        self.paragraph(f"📪{label}：\n")
        if blank_line:
            self.append("\n")
        self.append(value, "code")

    def section(self, other: "TronMessage") -> None:
        """整段拼接，保留地址和交易链接在新正文中的位置。"""
        if self.offset:
            self.append("\n\n")
        self.entities.extend({**entry, "offset": self.offset + entry["offset"]} for entry in other.entities)
        self.parts.extend(other.parts)
        self.offset += other.offset
