import json
import logging
import random
import time
from collections import defaultdict, deque
from datetime import UTC, datetime

from . import market
from .domain import detect, stats
from .providers import AuthError, RateLimiter, Wait, backoff


def now():
    return int(time.time())


def stamp(t):
    return datetime.fromtimestamp(t, UTC).strftime("%d.%m %H:%M:%S") if t else "—"


class HealthService:
    def __init__(self):
        self.start = now()
        self.requests = self.errors = self.checked = self.success = 0
        self.api = "Ожидание"
        self.logs = deque(maxlen=12)

    def error(self, exc):
        self.errors += 1
        msg = stamp(now()) + " " + type(exc).__name__
        self.logs.append(msg)
        logging.getLogger("radar").error(msg)


async def catalog(db):
    return {r.cid: r.title or str(r.cid) for r in await db.rows("SELECT * FROM collections")}


def pick_collection(ready, last_cid):
    """Draw without replacement from the least visited eligible round."""
    level = min(r.sweep for r in ready)
    pool = [r for r in ready if r.sweep == level]
    return random.choice([r for r in pool if r.cid != last_cid] or pool)


class ScannerService:
    def __init__(self, cfg, store, provider):
        self.cfg, self.store, self.provider = cfg, store, provider
        self.health = HealthService()
        self.source = "DEMO" if cfg.mock_mode else "Telegram Marketplace"
        self.rate = RateLimiter(0 if cfg.mock_mode else cfg.request_gap)
        self.ready = False
        self.turn = 0
        self.last_cid = None

    async def request(self, *args):
        result = await self.rate.call(*args)
        self.health.requests += 1
        self.health.api = "OK"
        return result

    async def refresh(self):
        data = await self.request(self.provider.catalog)
        if not data:
            raise ValueError("Empty catalog")
        async with self.store.tx() as db:
            for cid, title in data.items():
                await db.do(
                    "INSERT INTO collections(cid,title) VALUES(?,?) ON CONFLICT(cid) DO UPDATE SET title=excluded.title",
                    cid,
                    title,
                )
                await db.do(
                    "INSERT OR IGNORE INTO scan_state(cid,sweep) SELECT ?,coalesce(min(sweep),0) FROM scan_state",
                    cid,
                )
            await db.put("catalog", now() + self.cfg.catalog_seconds)
        self.ready = True

    async def scan(self, cid):
        async with self.store.tx() as db:
            state = await db.one("SELECT * FROM scan_state JOIN collections USING(cid) WHERE cid=?", cid)
        gifts = {}
        removed = set()
        total = None
        # Fetch latest changes last, immediately before committing the mixed sample.
        recent_rank = {}
        for price in (True, False):
            offset = ""
            seen = set()
            for _ in range(self.cfg.pages if self.cfg.mock_mode else 1):
                if offset in seen:
                    break
                seen.add(offset)
                batch = await self.request(
                    self.provider.page, cid, price, offset, self.cfg.page_limit, state.step
                )
                total = batch.count
                for gift in batch.gifts:
                    gifts[gift.gid] = gift
                    if not price:
                        recent_rank.setdefault(gift.gid, len(recent_rank))
                removed.update(batch.unavailable)
                offset = batch.offset
                if not offset:
                    break
            if price and total and hasattr(self.provider, "stars_page"):
                # TON-only items can fill the entire mixed price page.
                stars = await self.request(self.provider.stars_page, cid, min(20, self.cfg.page_limit))
                for gift in stars.gifts:
                    gifts[gift.gid] = gift
        ts = now()
        offers = defaultdict(dict)
        for g in gifts.values():
            for c, p in g.prices.items():
                offers[c][g.gid] = p
        async with self.store.tx() as db:
            watchers = [
                u
                for u in await db.rows("SELECT * FROM user_settings WHERE paused=0")
                if u.uid in self.cfg.users and cid not in json.loads(u.muted)
            ]
            drops = {}
            arrivals = set()
            old = {
                (r.gid, r.currency): r
                for r in await db.rows(
                    "SELECT * FROM listings JOIN gifts USING(gid) WHERE cid=? AND status='ACTIVE'", cid
                )
            }
            await db.do(
                "UPDATE listings SET status='UNKNOWN' WHERE status='ACTIVE' AND gid IN (SELECT gid FROM gifts WHERE cid=?)",
                cid,
            )
            await db.batch(
                """INSERT INTO gifts VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(gid) DO UPDATE SET
    slug=excluded.slug,num=excluded.num,model=excluded.model,background=excluded.background,symbol=excluded.symbol,rarity=excluded.rarity,media=excluded.media,link=excluded.link""",
                [
                    (
                        g.gid,
                        cid,
                        g.slug,
                        g.num,
                        g.model,
                        g.background,
                        g.symbol,
                        json.dumps(g.rarity),
                        g.media,
                        g.link,
                    )
                    for g in gifts.values()
                ],
            )
            unchanged = []
            for g in gifts.values():
                for c, p in g.prices.items():
                    prev = old.get((g.gid, c)) or await db.one(
                        "SELECT * FROM listings WHERE gid=? AND currency=?", g.gid, c
                    )
                    kind = detect(prev, p)
                    version = (prev.version if prev else 0) + bool(kind)
                    changed = bool(prev and prev.price != p)
                    if not kind:
                        unchanged.append((ts, g.gid, c))
                        continue
                    await db.do(
                        "INSERT OR REPLACE INTO listings VALUES(?,?,?,?,?,?,?,?,?)",
                        g.gid,
                        c,
                        p,
                        prev.price if changed else prev.previous if prev else None,
                        prev.first if prev else ts,
                        ts,
                        ts if changed else prev.changed if prev else None,
                        "ACTIVE",
                        version,
                    )
                    if changed or not prev:
                        await db.do(
                            "INSERT INTO price_history VALUES(?,?,?,?,?)", g.gid, c, p, ts, version
                        )
                    if state.baseline:
                        eid = await self.record(db, g.gid, c, kind, version, ts)
                        if kind == "PRICE_DROP":
                            drops[g.gid, c] = (eid, prev.price)
                        elif kind in ("NEW_LISTING", "RELISTED"):
                            arrivals.add((g.gid, c))
            await db.batch(
                "UPDATE listings SET status='ACTIVE',last=? WHERE gid=? AND currency=?", unchanged
            )
            await market.observe(
                db,
                state,
                self.source,
                ts,
                gifts,
                offers,
                watchers,
                self.cfg.queue_limit,
                drops,
                recent_rank,
                arrivals,
            )
            for gid in removed - gifts.keys():
                for r in await db.rows(
                    "SELECT * FROM listings JOIN gifts USING(gid) WHERE gid=? AND cid=? AND status!='INACTIVE'",
                    gid,
                    cid,
                ):
                    await db.do(
                        "UPDATE listings SET status='INACTIVE',version=version+1 WHERE gid=? AND currency=?",
                        gid,
                        r.currency,
                    )
                    if state.baseline:
                        await self.record(db, gid, r.currency, "LISTING_UNAVAILABLE", r.version + 1, ts)
            for c, values in offers.items():
                if values:
                    await db.do(
                        "INSERT OR REPLACE INTO collection_snapshots VALUES(?,?,?,?,?,?)",
                        cid,
                        c,
                        ts,
                        *stats(values.values()),
                    )
            await db.do("UPDATE collections SET checked=?,total=? WHERE cid=?", ts, total, cid)
            delay = int(await db.get("interval", 5 if self.cfg.offline else self.cfg.interval))
            await db.do(
                "UPDATE scan_state SET baseline=1,step=step+1,sweep=sweep+1,errors=0,due=? WHERE cid=?",
                ts + delay,
                cid,
            )
        self.health.checked += len(gifts)
        self.health.success = ts

    async def record(self, db, gid, currency, kind, version, ts):
        result = await db.do(
            "INSERT INTO events(source,gid,currency,kind,version,at) VALUES(?,?,?,?,?,?)",
            self.source,
            gid,
            currency,
            kind,
            version,
            ts,
        )
        return result.lastrowid

    async def cycle(self):
        async with self.store.tx() as db:
            if int(await db.get("paused")) or int(await db.get("flood")) > now():
                return
            refresh = not self.ready or int(await db.get("catalog")) <= now()
            if int(await db.get("retry")) > now():
                if not self.ready:
                    return
                refresh = False
            todo = await db.rows("SELECT * FROM scan_state WHERE due<=?", now())
        item = None
        try:
            if refresh:
                await self.refresh()
                async with self.store.tx() as db:
                    await db.put("failures", 0)
            elif todo:
                item = pick_collection(todo, self.last_cid)
                # During the initial sweep, reserve every fourth turn for a due recheck.
                if not item.baseline and self.turn % 4 == 0:
                    rechecks = [r for r in todo if r.baseline]
                    if rechecks:
                        item = pick_collection(rechecks, self.last_cid)
                self.last_cid = item.cid
                self.turn += 1
                await self.scan(item.cid)
        except Exception as e:  # noqa: BLE001 - isolate failures per collection
            self.health.error(e)
            self.health.api = type(e).__name__
            async with self.store.tx() as db:
                if isinstance(e, Wait):
                    await db.put("flood", now() + e.seconds + 1)
                elif isinstance(e, AuthError):
                    await db.put("paused", 1)
                    await db.put("alert", 1)
                elif item:
                    await db.do(
                        "UPDATE scan_state SET errors=errors+1,sweep=sweep+1,due=? WHERE cid=?",
                        now() + int(backoff(item.errors + 1)),
                        item.cid,
                    )
                else:
                    count = int(await db.get("failures")) + 1
                    await db.put("retry", now() + int(backoff(count)))
                    await db.put("failures", count)

    async def cleanup(self):
        async with self.store.tx() as db:
            cutoff = now() - 86400 * self.cfg.keep_days
            for table in ("price_history", "collection_snapshots"):
                await db.do(f"DELETE FROM {table} WHERE at<?", cutoff)
            await db.do(
                "DELETE FROM notifications WHERE status!='pending' AND eid IN (SELECT eid FROM events WHERE at<?)",
                cutoff,
            )
            await db.do(
                "DELETE FROM events WHERE at<? AND NOT EXISTS(SELECT 1 FROM notifications n WHERE n.eid=events.eid)",
                cutoff,
            )
            await db.put("clean", now() + 86400)
