import asyncio
from collections import OrderedDict
from html import escape

from aiogram import Bot, Dispatcher
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup

from . import commands
from .listing import listing_card
from .market import TITLES, archive_stale
from .providers import AuthError, Wait, backoff
from .scanner import now


def keyboard(buttons):
    rows = []
    previous = None
    actions = tuple(action for _, action in buttons)
    home = actions[:2] == ("lowest:TON:0", "upgrades")
    settings = actions[:2] == ("scanner", "price:TON")
    panel = actions[:2] == ("price:TON", "price:Stars")
    for name, action in buttons:
        kwargs = {"url": action} if action.startswith("https://t.me/nft/") else {"callback_data": action}
        group = action.partition(":")[0]
        if name.startswith("✓"):
            kwargs["style"] = "success" if group in ("tick", "cap") else "primary"
        elif action == "toggle" and "Возобновить" in name:
            kwargs["style"] = "success"
        elif home and action == "price:TON":
            kwargs["style"] = "primary"
        paired_section = (home or settings) and action in actions[:6]
        footer = panel and group in ("lowest", "home")
        currency_tabs = actions[:2] == ("lowest:Stars:0", "lowest:TON:0") and action in actions[:2]
        if paired_section or footer or currency_tabs:
            group = "pair"
        button = InlineKeyboardButton(text=name, **kwargs)
        if group == "exact":
            group = "step"
        width = {"price": 2, "tick": 3, "step": 3, "cap": 2, "pair": 2}.get(group, 1)
        if previous == group and len(rows[-1]) < width:
            rows[-1].append(button)
        else:
            rows.append([button])
        previous = group
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def menu_text(text):
    first, separator, rest = text.partition("\n")
    return f"<b>{escape(first)}</b>{separator}{escape(rest)}"


def quiet(hours, ts):
    if not hours:
        return False
    a, b = map(int, hours.split())
    h = ts // 3600 % 24
    return a <= h < b if a < b else h >= a or h < b


async def next_cards(db, uid, ts, limit, mix):
    """Space out each collection based on successful sends, not attempted deliveries."""
    return await db.rows(
        """WITH seen AS (
             SELECT coalesce(e.collection_id,g.cid) AS collection,max(n.sent_at) AS shown
             FROM notifications n JOIN events e USING(eid) LEFT JOIN gifts g USING(gid)
             WHERE n.uid=? AND n.sent_at>? AND n.status='sent' GROUP BY collection
           )
           SELECT n.*,c.cid,g.gid,g.media,g.link,g.num,g.model,g.background,g.symbol,
                  g.rarity,c.title,events.kind,events.at
           FROM notifications n JOIN events USING(eid)
           LEFT JOIN gifts g USING(gid) JOIN collections c ON c.cid=coalesce(events.collection_id,g.cid)
           LEFT JOIN seen ON seen.collection=c.cid
           WHERE n.uid=? AND n.status='pending' AND n.due<=?
             AND events.kind IN ('CHEAPEST','UPGRADE','PRICE_DROP','DEAL')
             AND (n.priority=1 OR seen.shown IS NULL OR seen.shown<=? OR
                 (seen.shown < (SELECT max(shown) FROM seen) AND seen.shown<=?))
           ORDER BY n.priority DESC,
             CASE WHEN events.kind='UPGRADE' AND events.at<? THEN 0
                  WHEN events.at>=? THEN 1 ELSE 2 END,
             seen.shown IS NOT NULL, events.at DESC,
             CASE events.kind WHEN 'UPGRADE' THEN 0 WHEN 'CHEAPEST' THEN 1 ELSE 2 END,
             n.nid LIMIT ?""",
        uid,
        ts - 15 if mix else ts,
        uid,
        ts,
        ts - 8,
        ts - 3,
        ts - 30,
        ts - 15,
        limit,
    )


class TelegramBot:
    def __init__(self, menu):
        self.menu = menu
        self.bot = Bot(menu.s.cfg.bot_token.get_secret_value())
        self.dp = Dispatcher()
        self.dp.message.register(self.message)
        self.dp.callback_query.register(self.callback)
        self.lock = asyncio.Lock()
        self.until = 0
        self.registered = set()
        self.polling = False

    async def register(self, uid):
        if uid in self.registered:
            return
        try:
            await commands.publish(self.bot, uid, uid in self.menu.s.cfg.admins)
        except (TelegramAPIError, OSError) as exc:
            self.menu.s.health.error(exc)
            if isinstance(exc, TelegramRetryAfter):
                self.until = now() + exc.retry_after + 1
            return
        self.registered.add(uid)

    async def call(self, fn, *args, **kwargs):
        async with self.lock:
            await asyncio.sleep(max(0, self.until - now()))
            try:
                return await fn(*args, **kwargs)
            except TelegramRetryAfter as e:
                self.until = now() + e.retry_after + 1
                raise

    async def message(self, m):
        if m.chat.type != "private" or m.chat.id not in self.menu.s.cfg.users:
            return
        text = m.text or ""
        key = commands.route(text)
        body, b = await self.menu.handle(m.chat.id, key, text)
        await self.call(m.answer, menu_text(body), parse_mode="HTML", reply_markup=keyboard(b))
        if self.polling and key == "home":
            await self.register(m.chat.id)

    async def callback(self, q):
        m = q.message
        if (
            not m
            or m.chat.type != "private"
            or q.from_user.id != m.chat.id
            or m.chat.id not in self.menu.s.cfg.users
        ):
            return
        text, b = await self.menu.handle(m.chat.id, q.data or "home")
        feedback = None
        if (q.data or "").startswith(("tick:", "step:", "cap:")) and "Лимит цены" in text:
            feedback = "Сохранено"
        try:
            await self.call(q.answer, text=feedback)
        except TelegramBadRequest as e:
            self.menu.s.health.error(e)
        text = menu_text(text)
        if getattr(m, "text", None):
            try:
                return await self.call(m.edit_text, text, parse_mode="HTML", reply_markup=keyboard(b))
            except TelegramBadRequest as e:
                if "not modified" in str(e):
                    return
                self.menu.s.health.error(e)
        await self.call(
            self.bot.send_message, m.chat.id, text, parse_mode="HTML", reply_markup=keyboard(b)
        )

    async def send(self, u, text, buttons, silent, photo=None):
        kb = keyboard(buttons)
        if photo and len(text) <= 1024:
            try:
                return await self.call(
                    self.bot.send_photo,
                    u,
                    BufferedInputFile(photo, filename="preview.jpg"),
                    caption=text[:1024],
                    reply_markup=kb,
                    disable_notification=silent,
                )
            except TelegramBadRequest as e:
                self.menu.s.health.error(e)
        return await self.call(
            self.bot.send_message, u, text[:4096], reply_markup=kb, disable_notification=silent
        )

    async def send_listing(self, u, row, silent, siblings=()):
        lookup = getattr(self.menu.s.provider, "public_owner", None)
        owner = lookup(row.gid) if lookup else None
        card = listing_card(row, owner, siblings)
        try:
            return await self.call(self.bot.send_message, u, disable_notification=silent, **card)
        except TelegramBadRequest as exc:
            self.menu.s.health.error(exc)
            return await self.send(
                u,
                "\n\n".join(r.body for r in (row, *siblings)),
                [("Показать подарок", row.link)],
                silent,
            )

    async def poll(self):
        self.polling = True
        async with self.menu.s.store.tx() as db:
            existing = {r.uid for r in await db.rows("SELECT uid FROM users")}
        for uid in existing & self.menu.s.cfg.users:
            await self.register(uid)
        await self.dp.start_polling(
            self.bot, handle_signals=False, close_bot_session=False, handle_as_tasks=False
        )


class Console:
    async def send(self, u, text, buttons, silent, photo=None):
        print("\n" + text, flush=True)


class NotificationService:
    def __init__(self, s, sink):
        self.s, self.sink = s, sink
        self.last_user = 0
        self.photos = OrderedDict()

    async def preview(self, mid, flood, link):
        if mid in self.photos:
            self.photos.move_to_end(mid)
            return self.photos[mid]
        if not mid or self.s.cfg.mock_mode or flood > now() or self.s.health.api != "OK":
            return None
        try:
            provider = self.s.provider
            if link and hasattr(provider, "recover_media") and mid not in provider.media:
                await self.s.rate.call(provider.recover_media, mid, link.rsplit("/", 1)[-1])
            photo = await self.s.rate.call(self.s.provider.preview, mid)
            if photo and len(photo) <= 256000:
                self.photos[mid] = photo
                if len(self.photos) > 256:
                    self.photos.popitem(last=False)
            return photo
        except Wait as e:
            async with self.s.store.tx() as db:
                await db.put("flood", now() + e.seconds + 1)
        except AuthError:
            async with self.s.store.tx() as db:
                await db.put("paused", 1)
                await db.put("alert", 1)
        except Exception as e:  # noqa: BLE001 - optional media must never block text
            self.s.health.error(e)
        return None

    async def deliver(self):
        ts = now()
        async with self.s.store.tx() as db:
            if int(await db.get("bot_wait")) > ts:
                return
            await archive_stale(db, ts)
            alert = int(await db.get("alert"))
            flood = int(await db.get("flood"))
            rows = []
            single = False
            for u in sorted(self.s.cfg.users, key=lambda uid: (uid <= self.last_user, uid)):
                pref = await db.one("SELECT * FROM user_settings WHERE uid=?", u)
                if not pref:
                    continue
                if pref.paused or quiet(pref.quiet, ts):
                    continue
                rows = await next_cards(
                    db, u, ts, 10 if pref.digest else 1, not pref.digest and not self.s.cfg.mock_mode
                )
                if rows:
                    if not pref.digest and rows[0].kind in TITLES and rows[0].link:
                        single = True
                        if isinstance(self.sink, TelegramBot):
                            first = rows[0]
                            rows = list(rows) + list(
                                await db.rows(
                                    """SELECT n.*,e.kind FROM notifications n JOIN events e USING(eid)
                                WHERE n.uid=? AND n.nid<>? AND e.gid=? AND e.at=?
                                AND n.status='pending' AND n.due<=?
                                AND e.kind IN ('PRICE_DROP','CHEAPEST','DEAL')
                                ORDER BY n.nid LIMIT 1""",
                                    u,
                                    first.nid,
                                    first.gid,
                                    first.at,
                                    ts,
                                )
                            )
                    self.last_user = u
                    break
        if alert:
            for admin in self.s.cfg.admins:
                try:
                    await self.sink.send(
                        admin, "Сканер остановлен. Проверьте авторизацию MTProto локально.", [], False
                    )
                except TelegramRetryAfter as e:
                    async with self.s.store.tx() as db:
                        await db.put("bot_wait", now() + e.retry_after + 1)
                    return
                except (OSError, TelegramAPIError) as e:
                    self.s.health.error(e)
            async with self.s.store.tx() as db:
                await db.put("alert", 0)
        if not rows:
            return
        x = rows[0]
        photo = None
        buttons = []
        if pref.digest:
            text = (
                "Сводка · "
                + self.s.source
                + "\n"
                + "\n\n".join("\n".join(r.body.splitlines()[:3])[:350] for r in rows)
            )
            buttons = [("История", "history")]
        elif x.kind == "UPGRADE":
            text = x.body
            buttons = [("Открыть коллекцию", f"detail:{x.cid}"), ("Все апгрейды", "upgrades")]
        elif not single or not isinstance(self.sink, TelegramBot):
            text = x.body
            buttons = [("Показать подарок", x.link)] if x.link else []
            buttons.append(("Подробнее", f"detail:{x.cid}"))
            photo = await self.preview(x.media, flood, x.link)
        failure = None
        sent_photo = False
        native = False
        try:
            if single and isinstance(self.sink, TelegramBot):
                result = await self.sink.send_listing(u, x, bool(pref.silent), rows[1:])
                native = bool(getattr(result, "link_preview_options", None))
            else:
                result = await self.sink.send(u, text, buttons, bool(pref.silent), photo)
            sent_photo = bool(photo and getattr(result, "photo", None))
        except (OSError, TelegramAPIError, ValueError) as e:
            self.s.health.error(e)
            failure = e
        async with self.s.store.tx() as db:
            if native:
                await db.put("native_sent", int(await db.get("native_sent")) + 1)
            if sent_photo:
                await db.put("photos_sent", int(await db.get("photos_sent")) + 1)
            if isinstance(failure, TelegramRetryAfter):
                await db.put("bot_wait", now() + failure.retry_after + 1)
            delivered_at = now() if failure is None else None
            for r in rows:
                attempts = r.attempts + 1
                status = (
                    "sent"
                    if not failure
                    else "failed"
                    if attempts >= 5 or isinstance(failure, TelegramForbiddenError)
                    else "pending"
                )
                await db.do(
                    "UPDATE notifications SET attempts=?,status=?,due=?,sent_at=? WHERE nid=?",
                    attempts,
                    status,
                    now() + int(backoff(attempts)),
                    delivered_at,
                    r.nid,
                )
