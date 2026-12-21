"""只读获取欧易公开 USDT/CNY 挂单，不发送用户、金额或支付信息。"""

import gzip
import json
import re
import time
import unicodedata
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from http.client import HTTPException
from io import BytesIO
from threading import Lock
from urllib.request import Request, urlopen

from botcore.network_health import pulse, request_generation

BOOKS_URL = (
    "https://www.okx.com/v3/c2c/tradingOrders/books?quoteCurrency=cny&baseCurrency=usdt"
    "&side={side}&paymentMethod=all&userType=all&showTrade=false&showFollow=false"
    "&showAlreadyTraded=false&isAbleFilter=false"
)
MAX_BYTES = 1_500_000
CACHE_SECONDS = 10
RETRY_SECONDS = 3
TIMEOUT = 6
NUMBER = re.compile(r"[0-9]{1,16}(?:\.[0-9]{1,8})?")


class PriceUnavailable(Exception):
    """当前没有可验证的报价。"""


class PriceDisabled(PriceUnavailable):
    """当前机器人进程已关闭行情网络。"""


@dataclass(frozen=True)
class Offer:
    price: Decimal
    name: str
    merchant_type: str
    payments: tuple[str, ...]


@dataclass(frozen=True)
class PriceBook:
    quoted_at: datetime
    offers: tuple[Offer, ...]


def _positive(value: object) -> Decimal | None:
    if not isinstance(value, str) or not NUMBER.fullmatch(value):
        return None
    number = Decimal(value)
    return number if number > 0 else None


def _parse_offers(payload: object, side: str) -> tuple[Offer, ...]:
    if not isinstance(payload, dict) or payload.get("code") not in ("0", 0):
        raise PriceUnavailable
    data = payload.get("data")
    rows = data.get(side) if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise PriceUnavailable
    offers = []
    for row in rows:
        if not isinstance(row, dict) or (
            row.get("side") != side or row.get("baseCurrency") != "usdt" or row.get("quoteCurrency") != "cny"
        ):
            continue
        price = _positive(row.get("price"))
        name = row.get("nickName")
        methods = row.get("paymentMethods")
        if not price or not _positive(row.get("availableAmount")) or not isinstance(name, str):
            continue
        if not isinstance(methods, list) or not all(isinstance(item, str) for item in methods):
            continue
        # 商家名称按单行纯文本显示，避免换行、方向控制符等伪造下一行报价。
        name = "".join(ch for ch in name if not unicodedata.category(ch).startswith("C"))
        name = " ".join(name.split())[:32]
        if name and methods:
            offers.append(Offer(price, name, str(row.get("creatorType", "")), tuple(methods)))
    if rows and not offers:
        raise PriceUnavailable
    return tuple(sorted(offers, key=lambda ad: ad.price, reverse=side == "buy"))


def _fetch_book(side: str) -> PriceBook:
    request = Request(BOOKS_URL.format(side=side), headers={
        "Accept": "application/json", "Accept-Encoding": "gzip",
        "User-Agent": "Telegram-TRON-Bot (USDT-CNY quotes)",
    })
    try:
        with urlopen(request, timeout=TIMEOUT) as response:
            raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise PriceUnavailable
            if response.headers.get("Content-Encoding") == "gzip":
                with gzip.GzipFile(fileobj=BytesIO(raw)) as compressed:
                    raw = compressed.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise PriceUnavailable
        offers = _parse_offers(json.loads(raw), side)
    except (OSError, HTTPException, ValueError, EOFError, zlib.error, RecursionError):
        raise PriceUnavailable from None
    return PriceBook(datetime.now(timezone.utc), offers)


class _Market:
    """每个方向独立合并同一进程内的并发请求，过期后不再展示旧单。"""

    def __init__(self, side: str):
        self.side = side
        self.lock = Lock()
        self.book: PriceBook | None = None
        self.expires = 0.0
        self.generation: str | None = None

    def read(self) -> PriceBook:
        if not self.lock.acquire(timeout=TIMEOUT):
            raise PriceUnavailable
        try:
            # 等待并发查询时管理员也可能关停，只有实际拉取才更新最近调用状态。
            generation = request_generation("usdt_price")
            if generation is None:
                raise PriceDisabled
            if self.generation != generation:
                self.expires = 0.0
                self.generation = generation
            if time.monotonic() >= self.expires:
                try:
                    self.book = _fetch_book(self.side)
                except PriceUnavailable:
                    self.book = None
                    self.expires = time.monotonic() + RETRY_SECONDS
                    pulse("usdt_price", state="error", reason="request_failed", generation=generation)
                    raise
                self.expires = time.monotonic() + CACHE_SECONDS
                pulse("usdt_price", generation=generation)
            if self.book is None:
                raise PriceUnavailable
            return self.book
        finally:
            self.lock.release()


# 用户买入时读取商家卖单，用户卖出时读取商家买单。
_markets = {"buy": _Market("sell"), "sell": _Market("buy")}


def get_book(direction: str) -> PriceBook:
    return _markets[direction].read()
