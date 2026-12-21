"""只读获取 Fragment 的 +888 在售号码和同页 TON 美元参考价。"""

import gzip
import re
import time
import zlib
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from html.parser import HTMLParser
from http.client import HTTPException, HTTPSConnection
from io import BytesIO
from threading import Lock

from botcore.network_health import pulse, request_generation


TIMEOUT = 8
MAX_BYTES = 1_500_000
CACHE_SECONDS = 30
RETRY_SECONDS = 5
PRICE = re.compile(r"(?:[0-9]{1,12}|[0-9]{1,3}(?:,[0-9]{3}){1,3})(?:\.[0-9]{1,9})?")
RATE = re.compile(r'"tonRate"\s*:\s*([0-9]{1,9}(?:\.[0-9]{1,24})?)\s*[,}]')


class MarketUnavailable(Exception):
    """行情读取已关闭、暂时失败或缺少可验证的报价。"""


@dataclass(frozen=True)
class Listing:
    number: str
    ton: Decimal

    @property
    def url(self) -> str:
        return f"https://fragment.com/number/{self.number}"

    @property
    def display_number(self) -> str:
        if len(self.number) == 7:
            return f"+888 {self.number[3]} {self.number[4:]}"
        return f"+888 {self.number[3:7]} {self.number[7:]}"


@dataclass(frozen=True)
class Market:
    listings: tuple[Listing, ...]
    usd: Decimal | None
    fetched_at: datetime

    def top(self, no_four: bool = False) -> tuple[Listing, ...]:
        # 同价保留挂牌页顺序，同一号码只取最低价。
        result = {}
        for item in sorted(self.listings, key=lambda entry: entry.ton):
            if no_four and "4" in item.number:
                continue
            result.setdefault(item.number, item)
            if len(result) == 3:
                break
        return tuple(result.values())


class _SalePage(HTMLParser):
    """只配对同一挂单行的号码、详情路径、在售状态和 TON 价格。"""

    def __init__(self):
        super().__init__()
        self.listings: list[Listing] = []
        self.usd: Decimal | None = None
        self.selected = False
        self.filters = {}
        self.in_script = False
        self.row: dict[str, str] | None = None
        self.links: set[str] = set()
        self.field = ""
        self.complete = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()
        if tag == "script":
            self.in_script = True
        elif tag == "li":
            self.selected = "selected" in classes
        elif tag == "a" and self.selected:
            self.filters[attributes.get("data-field")] = attributes.get("data-value")
        elif tag == "tr" and "tm-row-selectable" in classes:
            self.row = {}
            self.links.clear()
        elif self.row is not None:
            if tag == "a":
                self.links.add(attributes.get("href") or "")
            elif tag == "div":
                if "tm-status-avail" in classes:
                    self.field = "available"
                elif "tm-value" in classes:
                    self.field = "price" if "icon-ton" in classes else "number"

    def handle_data(self, data):
        if self.row is not None and self.field:
            self.row[self.field] = data.strip()
        elif self.in_script and data.lstrip().startswith("ajInit("):
            match = RATE.search(data)
            if match:
                self.usd = Decimal(match[1]) or None

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False
        elif tag == "li":
            self.selected = False
        elif tag == "div":
            self.field = ""
        elif tag == "tr" and self.row is not None:
            if self.row.get("available") == "For sale":
                self.listings.append(self._listing(self.row))
            self.row = None
        elif tag == "tbody" and self.listings:
            self.complete = True

    def _listing(self, row: dict[str, str]) -> Listing:
        # 静默跳过损坏的在售行可能把第二低价当成地板价，引起错误提醒。
        number = row.get("number", "").replace(" ", "").removeprefix("+")
        price = row.get("price", "")
        if not re.fullmatch(r"888(?:[0-9]{8}|8[0-9]{3})", number) or self.links != {f"/number/{number}"}:
            raise MarketUnavailable
        if not PRICE.fullmatch(price) or (ton := Decimal(price.replace(",", ""))) <= 0:
            raise MarketUnavailable
        return Listing(number, ton)

    def market(self) -> Market:
        if not self.complete or self.filters.get("filter") != "sale" or self.filters.get("sort") != "price_asc":
            raise MarketUnavailable
        return Market(tuple(self.listings), self.usd, datetime.now(timezone.utc))


def _fetch_market() -> Market:
    headers = {"Accept": "text/html", "Accept-Encoding": "gzip", "User-Agent": "Telegram-TRON-Bot (+888 quotes)"}
    try:
        with closing(HTTPSConnection("fragment.com", timeout=TIMEOUT)) as client:
            client.request("GET", "/numbers?sort=price_asc&filter=sale", headers=headers)
            with client.getresponse() as response:
                if response.status != 200:
                    raise MarketUnavailable
                raw = response.read(MAX_BYTES + 1)
                encoding = response.getheader("Content-Encoding", "identity").lower()
        if len(raw) > MAX_BYTES or encoding not in ("identity", "gzip"):
            raise MarketUnavailable
        if encoding == "gzip":
            with gzip.GzipFile(fileobj=BytesIO(raw)) as compressed:
                raw = compressed.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise MarketUnavailable
        page = _SalePage()
        page.feed(raw.decode("utf-8"))
        page.close()
        return page.market()
    except (OSError, HTTPException, ValueError, EOFError, zlib.error):
        raise MarketUnavailable from None


class _MarketCache:
    """同进程内两个分类和汇率共享同一次拉取，失败后短暂退避且不展示过期结果。"""

    def __init__(self):
        self.lock = Lock()
        self.expires = 0.0
        self.generation: str | None = None
        self.market: Market | None = None

    def read(self) -> tuple[Market, bool]:
        if not self.lock.acquire(timeout=TIMEOUT):
            raise MarketUnavailable
        try:
            # 等并发查询结束后再查许可，最近一次开关变动前的行情和退避都失效。
            generation = request_generation("price_888")
            if generation is None:
                raise MarketUnavailable
            if self.generation != generation:
                self.expires = 0.0
                self.generation = generation
            cached = time.monotonic() < self.expires
            if not cached:
                try:
                    self.market = _fetch_market()
                except MarketUnavailable:
                    self.market = None
                    self.expires = time.monotonic() + RETRY_SECONDS
                    pulse("price_888", state="error", reason="request_failed", generation=generation)
                    raise
                self.expires = time.monotonic() + CACHE_SECONDS
                pulse("price_888", generation=generation)
            if self.market is None:
                raise MarketUnavailable
            return self.market, cached
        finally:
            self.lock.release()


_cache = _MarketCache()


def get_market() -> tuple[Market, bool]:
    return _cache.read()


def get_rate() -> tuple[Decimal, bool]:
    market, cached = get_market()
    if market.usd is None:
        raise MarketUnavailable
    return market.usd, cached
