import asyncio
import random
import re
import time
from abc import ABC, abstractmethod
from collections import OrderedDict
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

from PIL import Image
from telethon import TelegramClient, errors
from telethon import functions as f
from telethon import types as t

N = 10**9


def thumbnail_jpeg(raw):
    with Image.open(BytesIO(raw)) as src:
        if src.width * src.height > 2_000_000:
            raise ValueError("Thumbnail too large")
        rgba = src.convert("RGBA")
        result = Image.new("RGB", src.size, (34, 44, 59))
        result.paste(rgba, mask=rgba.getchannel("A"))
        buf = BytesIO()
        result.save(buf, "JPEG", quality=90)
        return buf.getvalue()


@dataclass
class Gift:
    gid: int
    cid: int
    prices: dict
    num: int | None = None
    slug: str | None = None
    model: str | None = None
    background: str | None = None
    symbol: str | None = None
    rarity: dict = field(default_factory=dict)
    media: int | None = None
    issued: int | None = None

    @property
    def link(self):
        if self.slug and re.fullmatch(r"[A-Za-z0-9_]{1,100}-[0-9]+", self.slug):
            return "https://t.me/nft/" + self.slug


@dataclass
class Page:
    gifts: list[Gift]
    offset: str | None
    count: int | None
    unavailable: tuple = ()


def normalize(x):
    if not isinstance(x, t.StarGiftUnique):
        raise TypeError("Unknown gift")
    prices = {}
    for p in x.resell_amount or []:
        if isinstance(p, t.StarsTonAmount):
            prices["TON"] = p.amount
        elif isinstance(p, t.StarsAmount) and not x.resale_ton_only:
            prices["Stars"] = p.amount * N + p.nanos
        elif not isinstance(p, t.StarsAmount):
            raise ValueError("Unknown currency")
    if any(not 0 < v < 2**63 for v in prices.values()):
        raise ValueError("Invalid price")
    g = Gift(x.id, x.gift_id, prices, x.num, x.slug)
    if not x.crafted and x.availability_issued and x.availability_issued > 0:
        g.issued = x.availability_issued
    for a in x.attributes or []:
        key = {
            t.StarGiftAttributeModel: "model",
            t.StarGiftAttributeBackdrop: "background",
            t.StarGiftAttributePattern: "symbol",
        }.get(type(a))
        if key:
            setattr(g, key, a.name)
            rarity = getattr(a, "rarity", None)
            if rarity is not None:
                g.rarity[key] = getattr(
                    rarity, "permille", type(rarity).__name__.removeprefix("StarGiftAttributeRarity")
                )
            if key == "model":
                g.media = getattr(a.document, "id", None)
    return g


class Wait(Exception):
    def __init__(self, seconds):
        self.seconds = seconds


class AuthError(Exception):
    pass


class RateLimiter:
    def __init__(self, gap):
        self.gap = gap
        self.lock = asyncio.Lock()
        self.until = 0

    async def call(self, fn, *args):
        async with self.lock:
            await asyncio.sleep(max(0, self.until - time.monotonic()))
            self.until = time.monotonic() + self.gap
            try:
                async with asyncio.timeout(45):
                    return await fn(*args)
            except (errors.FloodError, Wait) as exc:
                seconds = getattr(exc, "seconds", 60)
                self.until = time.monotonic() + seconds
                raise Wait(seconds) from exc
            except (errors.UnauthorizedError, errors.AuthKeyError, errors.ApiIdInvalidError) as exc:
                raise AuthError from exc


def backoff(n):
    return min(1800, 2 ** min(n, 11)) + random.uniform(1, 4)


class MarketplaceProvider(ABC):
    @abstractmethod
    async def catalog(self): ...
    @abstractmethod
    async def page(self, cid, price, offset, limit, step): ...
    async def close(self):
        return None


class MockMarketplaceProvider(MarketplaceProvider):
    async def catalog(self):
        return {1: "Demo Orbit", 2: "Demo Leaf", 3: "Demo Crystal"}

    async def page(self, cid, price, offset, limit, step):
        stage = step % 8
        base = cid * 100
        items = [
            Gift(
                base + i,
                cid,
                {"Stars": v * N, "TON": v * 1000000},
                i,
                None,
                "Moon" if i == 1 else "Sun",
                "Black" if i != 2 else "Blue",
                "Star",
                {"model": 15, "background": 10, "symbol": "Rare"},
                issued=100 + step // 4,
            )
            for i, v in [
                (1, [1500, 1500, 1200, 1200, 1700, 1700, 1700, 1500][stage]),
                (2, 1600),
                (3, 1400),
            ]
            if i != 3 or stage not in (0, 6)
        ]
        if stage == 5:
            return Page(items[:1], None, 3)
        if price:
            items.sort(key=lambda g: g.prices["Stars"])
        start = int(offset or 0)
        end = start + limit
        return Page(
            items[start:end],
            str(end) if end < len(items) else None,
            len(items),
            (base + 3,) if stage == 6 else (),
        )


def client(cfg, *, receive_updates=False):
    Path(cfg.session_path).parent.mkdir(parents=True, exist_ok=True)
    return TelegramClient(
        cfg.session_path,
        cfg.telegram_api_id,
        cfg.telegram_api_hash.get_secret_value(),
        flood_sleep_threshold=0,
        request_retries=0,
        connection_retries=1,
        receive_updates=receive_updates,
        entity_cache_limit=100,
    )


class TelegramMarketplaceProvider(MarketplaceProvider):
    def __init__(self, cfg):
        self.api = client(cfg)
        self.api.session.save_entities = False
        self.media = OrderedDict()
        self.public_owners = OrderedDict()
        for name in ("GetStarGiftsRequest", "GetResaleStarGiftsRequest", "GetUniqueStarGiftRequest"):
            if not hasattr(f.payments, name):
                raise RuntimeError("Telethon API incompatible")

    async def catalog(self):
        if not self.api.is_connected():
            await self.api.connect()
        if not await self.api.is_user_authorized():
            raise AuthError
        result = await self.api(f.payments.GetStarGiftsRequest(hash=0))
        return {
            x.id: x.title
            for x in result.gifts
            if isinstance(x, t.StarGift) and (x.title or x.availability_resale)
        }

    async def stars_page(self, cid, limit):
        return await self.page(cid, True, "", limit, 0, stars_only=True)

    async def page(self, cid, price, offset, limit, step, *, stars_only=False):
        if not self.api.is_connected():
            await self.api.connect()
        result = await self.api(
            f.payments.GetResaleStarGiftsRequest(
                gift_id=cid, offset=offset, limit=limit, sort_by_price=price, stars_only=stars_only
            )
        )
        gifts = []
        public = {
            u.id: (u.username, bool(u.premium))
            for u in result.users
            if isinstance(u, t.User) and u.username and not (u.bot or u.deleted or u.scam or u.fake)
        }
        for x in result.gifts:
            g = normalize(x)
            if g.cid != cid:
                raise ValueError("Collection mismatch")
            gifts.append(g)
            self.public_owners.pop(g.gid, None)
            if isinstance(x.owner_id, t.PeerUser) and x.owner_id.user_id in public:
                self.public_owners[g.gid] = (time.monotonic(), public[x.owner_id.user_id])
                if len(self.public_owners) > 500:
                    self.public_owners.popitem(last=False)
            for a in x.attributes or []:
                if isinstance(a, t.StarGiftAttributeModel) and g.media:
                    self.media[g.media] = a.document
                    if len(self.media) > 3000:
                        self.media.popitem(last=False)
        return Page(gifts, result.next_offset, result.count)

    def public_owner(self, gid):
        cached = self.public_owners.get(gid)
        if cached and time.monotonic() - cached[0] < 60:
            return cached[1]
        return None

    async def unavailable(self, gid, slug):
        response = await self.api(f.payments.GetUniqueStarGiftRequest(slug=slug))
        item = response.gift
        return (
            isinstance(item, t.StarGiftUnique)
            and item.id == gid
            and item.slug == slug
            and (item.burned or not item.resell_amount)
        )

    async def recover_media(self, mid, slug):
        result = await self.api(f.payments.GetUniqueStarGiftRequest(slug=slug))
        item = result.gift
        if not isinstance(item, t.StarGiftUnique) or item.slug != slug:
            return
        for attr in item.attributes or []:
            if isinstance(attr, t.StarGiftAttributeModel) and attr.document.id == mid:
                self.media[mid] = attr.document
                if len(self.media) > 3000:
                    self.media.popitem(last=False)
                break

    async def preview(self, mid):
        if mid in self.media:
            doc = self.media[mid]
            sizes = [
                x
                for x in doc.thumbs or []
                if isinstance(x, (t.PhotoSize, t.PhotoCachedSize, t.PhotoStrippedSize))
            ]
            if sizes:
                thumb = max(sizes, key=lambda x: getattr(x, "w", 0))
                raw = await self.api.download_media(doc, bytes, thumb=thumb)
                if raw:
                    return await asyncio.to_thread(thumbnail_jpeg, raw)

    async def close(self):
        await self.api.disconnect()
