import json
from collections import defaultdict

from . import commands, limits
from .domain import fmt, stats
from .scanner import catalog, now, stamp


def pagination(buttons, key, page, total, size=6):
    if page:
        buttons.append(("‹ Предыдущие", f"{key}:{page - 1}"))
    if (page + 1) * size < total:
        buttons.append(("Следующие ›", f"{key}:{page + 1}"))


class Menu:
    def __init__(self, scanner):
        self.s = scanner
        self.states = {}
        self.search = {}
        self.sort = {}
        self.history_anchor = {}

    async def handle(self, u, key="home", value=None):
        if u not in self.s.cfg.users:
            return "Доступ закрыт", []
        try:
            async with self.s.store.tx() as db:
                prefs = await db.user(u)
                body, b = await self.route(db, u, prefs, key, value)
                return ("ДЕМО · " if self.s.cfg.mock_mode else "") + body[:4000], b
        except (ValueError, KeyError, IndexError, OverflowError):
            return "Проверьте ввод или откройте меню заново.", [("Назад", "home")]

    async def route(self, db, u, prefs, key, value):
        cmd, _, arg = key.partition(":")
        if cmd in ("search", "reset", "sort") and arg not in ("history", "cat", "fav"):
            raise ValueError
        if cmd == "input" and not isinstance(value, str):
            raise ValueError
        admin = u in self.s.cfg.admins
        home = [("‹ Главное меню", "home")]
        if (
            cmd in ("admin", "health", "stats", "pause", "resume", "logs", "interval", "retry")
            and not admin
        ):
            return "Доступ закрыт", home
        if cmd != "input":
            self.states.pop(u, None)
        if cmd == "help":
            hints = "\n".join(
                f"/{item.command} — {item.description}" for item in commands.suggestions(admin)
            )
            return (
                "Команды Gift Radar\n\n"
                + hints
                + "\n\nВ /price → «Когда уведомлять» выбери условия. Лимит действует на новую цену. "
                "Счётчик апгрейдов не зависит от лимита."
            ), [("Лимит цены", "price:TON")] + home
        if cmd == "input":
            mode = self.states.get(u, {}).get("mode")
            if mode == "price":
                currency = self.states[u]["currency"]
                try:
                    price = limits.parse_limit(currency, value)
                except ValueError:
                    return "Введи положительную сумму. " + (
                        "Для Stars нужно целое число."
                        if currency == "Stars"
                        else "Пример для TON — 7,5."
                    ), [("Отмена", f"price:{currency}")]
                prefs = await limits.save(db, u, currency, price)
                self.states.pop(u, None)
                return limits.panel(prefs, currency)
            if mode == "quiet":
                start, end = map(int, value.split())
                if not (0 <= start < 24 and 0 <= end < 24 and start != end):
                    raise ValueError
                await db.do("UPDATE user_settings SET quiet=? WHERE uid=?", f"{start} {end}", u)
                return await self.route(db, u, await db.user(u), "settings", None)
            if mode == "search":
                if not 0 < len(value.strip()) <= 100:
                    raise ValueError
                cmd = self.states[u]["target"]
                self.search[u, cmd] = value.strip().casefold()
                self.states.pop(u)
            else:
                cmd = "home"
        if cmd == "mode":
            currency, _, choice = arg.partition(":")
            if currency not in limits.STEPS:
                raise ValueError
            if choice:
                prefs = await limits.save_mode(db, prefs, choice)
            return limits.mode_panel(prefs, currency)
        if cmd == "price":
            return limits.panel(prefs, arg)
        if cmd == "exact":
            if arg not in limits.STEPS:
                raise ValueError
            self.states[u] = {"mode": "price", "currency": arg}
            example = "7,5" if arg == "TON" else "750"
            return f"Своя сумма · {arg}\n\nОтправь максимальную цену числом, например {example}.", [
                ("‹ Отмена", f"price:{arg}")
            ]
        if cmd in ("cap", "tick", "step"):
            currency, action = arg.split(":")
            price = limits.move(currency, limits.ceiling(prefs, currency), action)
            prefs = await limits.save(db, u, currency, price)
            return limits.panel(prefs, currency)
        if cmd == "toggle":
            await db.do("UPDATE user_settings SET paused=1-paused WHERE uid=?", u)
            prefs = await db.user(u)
            cmd = "home"
        if cmd in (
            "home",
            "filters",
            "signals",
            "signal",
            "threshold",
            "new",
            "rule",
            "enable",
            "copy",
            "edit",
            "preset",
            "save",
            "skip",
            "delete",
            "confirm",
            "layout",
            "feed",
            "backstep",
        ):
            total = await db.val("SELECT count(*) FROM collections")
            state = (
                "Сканер на паузе"
                if int(await db.get("paused"))
                else "Уведомления на паузе"
                if prefs.paused
                else f"Коллекций в каталоге · {total}"
            )
            title = f"Gift Radar\n{state}\n\n💎 TON     {limits.label(prefs.max_ton)}\n⭐ Stars   {limits.label(prefs.max_stars)}"
            title += f"\n⚡ {limits.MODES[prefs.price_mode]}"
            return title, [
                ("🏷 Минимумы", "lowest:TON:0"),
                ("🆙 Апгрейды", "upgrades"),
                ("📉 Снижения", "drops"),
                ("Лимит цены", "price:TON"),
                ("🕘 История", "history"),
                ("⚙️ Настройки", "settings"),
                ("Возобновить уведомления" if prefs.paused else "Приостановить уведомления", "toggle"),
            ]
        if cmd in ("upgrades", "drops"):
            kind = "UPGRADE" if cmd == "upgrades" else "PRICE_DROP"
            page = int(arg or 0)
            if page < 0:
                raise ValueError
            rows = await db.rows(
                """SELECT n.body,g.link,g.num,c.title FROM notifications n JOIN events e USING(eid)
                LEFT JOIN gifts g USING(gid) JOIN collections c ON c.cid=coalesce(e.collection_id,g.cid)
                JOIN user_settings us ON us.uid=n.uid
                WHERE n.uid=? AND e.kind=? AND (e.kind='UPGRADE' OR
                CASE e.currency WHEN 'TON' THEN us.max_ton ELSE us.max_stars END IS NULL OR
                n.observed_price<=CASE e.currency WHEN 'TON' THEN us.max_ton ELSE us.max_stars END)
                ORDER BY n.nid DESC LIMIT 5 OFFSET ?""",
                u,
                kind,
                page * 4,
            )
            if not rows and not page and cmd == "upgrades":
                n = await db.val(
                    "SELECT count(*) FROM system_settings WHERE key LIKE 'market:%' AND json_extract(value,'$.issued')>0"
                )
                return (
                    f"Апгрейды · есть счётчики для {n} коллекций.\nПока не обнаружен рост счётчиков.",
                    [("Обновить", cmd)] + home,
                )
            buttons = [("Обновить", cmd)]
            if cmd == "drops":
                buttons.append(("Цена", "price:TON"))
            buttons.extend((f"{x.title} #{x.num}", x.link) for x in rows[:4] if x.link)
            pagination(buttons, cmd, page, page * 4 + len(rows), 4)
            return "\n\n".join(x.body[:900] for x in rows[:4]) or "Снижений пока нет", buttons + home
        if cmd == "lowest":
            currency, page = arg.split(":")
            p = int(page)
            if currency not in ("Stars", "TON") or p < 0:
                raise ValueError
            cap = limits.ceiling(prefs, currency)
            rows = await db.rows(
                """WITH prices AS (
                SELECT g.cid,g.num,g.link,c.title,l.price,l.last,
                       row_number() OVER(PARTITION BY g.cid ORDER BY l.price,g.gid) AS rank
                FROM listings l JOIN gifts g USING(gid) JOIN collections c USING(cid)
                WHERE l.currency=? AND l.status='ACTIVE' AND (? IS NULL OR l.price<=?))
                SELECT * FROM prices WHERE rank=1 ORDER BY price,cid LIMIT 9 OFFSET ?""",
                currency,
                cap,
                cap,
                p * 8,
            )
            lines = [
                f"Минимумы по коллекциям · {currency} {limits.label(cap)}\nНаблюдаемая выборка · UTC"
            ]
            if not rows:
                lines.append("Нет предложений в выбранном диапазоне.")
            b = [("Stars", "lowest:Stars:0"), ("TON", "lowest:TON:0"), ("Цена", f"price:{currency}")]
            for row in rows[:8]:
                label = f"{row.title or row.cid} #{row.num or '—'} · {fmt(row.price)} {currency}"
                lines.append(f"{label}\n{stamp(row.last)}")
                b.append((label, row.link or f"detail:{row.cid}"))
            pagination(b, f"lowest:{currency}", p, p * 8 + len(rows), 8)
            return "\n\n".join(lines), b + home
        if cmd in ("silent", "digest", "clearquiet", "unmute"):
            expr = {
                "silent": "silent=1-silent",
                "digest": "digest=CASE digest WHEN 0 THEN 900 WHEN 900 THEN 3600 ELSE 0 END",
                "clearquiet": "quiet=NULL",
                "unmute": "muted='[]'",
            }[cmd]
            await db.do("UPDATE user_settings SET " + expr + " WHERE uid=?", u)
            prefs = await db.user(u)
            cmd = "settings"
        if cmd == "settings":
            quiet = prefs.quiet.replace(" ", ":00 – ") + ":00 UTC" if prefs.quiet else "выключены"
            return (
                f"Настройки\n\nТихие часы · {quiet}\n{limits.summary(prefs)}",
                [
                    ("Сканер", "scanner"),
                    ("Лимит цены", "price:TON"),
                    ("Коллекции", "cat"),
                    ("Избранное", "fav"),
                    ("Статистика", "personal"),
                    ("🔇 Без звука" if prefs.silent else "🔔 Со звуком", "silent"),
                    ("Тихие часы", "quiet"),
                    *([("Убрать тихие часы", "clearquiet")] if prefs.quiet else []),
                    ("Сводка " + (f"{prefs.digest // 60} мин" if prefs.digest else "выкл."), "digest"),
                    *([("Вернуть скрытые коллекции", "unmute")] if json.loads(prefs.muted) else []),
                    ("Список команд", "help"),
                    *([("Управление", "admin")] if admin else []),
                ]
                + home,
            )
        if cmd in ("quiet", "search"):
            self.states[u] = {"mode": cmd, "target": arg}
            return (
                "Начало и конец в UTC, например 22 7"
                if cmd == "quiet"
                else "Введите часть названия или текста"
            ), home
        if cmd in (
            "admin",
            "health",
            "stats",
            "logs",
            "pause",
            "resume",
            "interval",
            "retry",
            "scanner",
        ):
            if cmd == "logs":
                return "\n".join(self.s.health.logs) or "Ошибок за сеанс нет", [("Назад", "admin")]
            if cmd == "retry":
                await db.do(
                    """UPDATE notifications SET status='pending',attempts=0,due=? WHERE nid IN
                    (SELECT nid FROM notifications JOIN events USING(eid) WHERE status='failed' AND kind IN ('CHEAPEST','UPGRADE','PRICE_DROP','DEAL') ORDER BY nid LIMIT
                    max(0,?-(SELECT count(*) FROM notifications WHERE status='pending')))""",
                    now(),
                    self.s.cfg.queue_limit,
                )
            if cmd in ("pause", "resume"):
                await db.put("paused", int(cmd == "pause"))
            if cmd == "interval":
                if not 10 <= int(arg) <= 3600:
                    raise ValueError
                await db.put("interval", arg)
                await db.do("UPDATE scan_state SET due=min(due,?) WHERE errors=0", now() + int(arg))
            paused = int(await db.get("paused"))
            h = self.s.health
            interval = int(await db.get("interval", 5 if self.s.cfg.offline else self.s.cfg.interval))
            total = await db.val("SELECT count(*) FROM collections")
            text = f"Сканер · {'пауза' if paused else h.api}\nКоллекций {total} · Проверено объявлений {h.checked}\nПоследняя проверка {stamp(h.success)} UTC"
            if cmd == "scanner":
                checked = await db.val("SELECT count(*) FROM scan_state WHERE baseline=1")
                repeated = await db.val("SELECT count(*) FROM scan_state WHERE step>=2")
                text += f"\nПервый обход {checked}/{total} · Повторно {repeated}/{total}"
                coverage = await db.val("SELECT count(*) FROM system_settings WHERE key LIKE 'market:%'")
                text += f"\nПроверка минимумов {coverage}/{total} · Stars и TON"
                wait = int(await db.get("flood")) - now()
                if wait > 0:
                    text += f"\nОжидание Telegram · {wait} с"
                return text, [("Обновить", "scanner")] + home
            pending = await db.val("SELECT count(*) FROM notifications WHERE status='pending'")
            failed = await db.val("SELECT count(*) FROM notifications WHERE status='failed'")
            count = await db.val("SELECT count(*) FROM users")
            stale = await db.val(
                "SELECT count(*) FROM collections WHERE checked IS NULL OR checked<?",
                now() - interval * 3,
            )
            text += f"\nРабота {now() - h.start} с · Запросы {h.requests} · Ошибки {h.errors}\nПользователи {count} · Очередь {pending} · Сбои {failed}\nБез свежих данных {stale} · Интервал {interval} с"
            return text, [
                ("Возобновить" if paused else "Пауза", "resume" if paused else "pause"),
                ("Ошибки", "logs"),
                ("Повторить сбои", "retry"),
            ] + [(f"{i} с", f"interval:{i}") for i in (30, 60, 180, 600)] + home
        if cmd == "reset":
            self.search.pop((u, arg), None)
            return await self.route(db, u, prefs, arg, None)
        if cmd == "sort":
            self.sort[u] = (self.sort.get(u, 0) + 1) % 3
            cmd, arg = arg, ""
        muted = set(json.loads(prefs.muted))
        if cmd in ("cat", "fav"):
            p = int(arg or 0)
            q = self.search.get((u, cmd), "")
            rows = await db.rows(
                """WITH minima AS (
                    SELECT g.cid,
                           min(CASE WHEN l.currency='Stars' THEN l.price END) stars,
                           min(CASE WHEN l.currency='TON' THEN l.price END) ton
                    FROM listings l JOIN gifts g USING(gid)
                    WHERE l.status='ACTIVE' GROUP BY g.cid
                )
                SELECT c.*,m.stars,m.ton,
                       EXISTS(SELECT 1 FROM favorites f WHERE f.uid=? AND f.cid=c.cid) fav
                FROM collections c LEFT JOIN minima m USING(cid)""",
                u,
            )
            rows = [
                r for r in rows if (cmd == "cat" or r.fav) and q in (r.title or str(r.cid)).casefold()
            ]
            order = ["title", "stars", "ton"][self.sort.get(u, 0)]
            rows.sort(key=lambda r: (r[order] is None, r[order]))
            b = [
                ("Поиск", "search:" + cmd),
                ("Сброс", "reset:" + cmd),
                ("Порядок · " + {"title": "А-Я", "stars": "Stars", "ton": "TON"}[order], "sort:" + cmd),
            ]
            lines = ["Наблюдаемые минимумы · UTC"]
            for r in rows[p * 6 : p * 6 + 6]:
                title = r.title or str(r.cid)
                lines.append(
                    f"{title} · {r.total if r.total is not None else '—'} объявл. · {'вкл' if r.cid not in muted else 'выкл'}\n{fmt(r.stars)} Stars · {fmt(r.ton)} TON · {stamp(r.checked)}"
                )
                b.append((("★ " if r.fav else "") + title, f"detail:{r.cid}"))
            pagination(b, cmd, p, len(rows))
            return "\n\n".join(lines), b + home
        if cmd in ("star", "detail", "mute", "model", "background"):
            cid = int(arg.split(":")[0])
            title = (await catalog(db))[cid]
            if cmd == "mute":
                await db.do(
                    "UPDATE user_settings SET muted=? WHERE uid=?",
                    json.dumps(sorted(set(json.loads(prefs.muted)) | {cid})),
                    u,
                )
                return "Скрыты уведомления коллекции " + title, home
            fav = await db.val("SELECT 1 FROM favorites WHERE uid=? AND cid=?", u, cid)
            if cmd == "star":
                await db.do(
                    "DELETE FROM favorites WHERE uid=? AND cid=?"
                    if fav
                    else "INSERT INTO favorites VALUES(?,?)",
                    u,
                    cid,
                )
                fav = not fav
            group = cmd if cmd in ("model", "background") else None
            data = defaultdict(list)
            for r in await db.rows(
                "SELECT * FROM listings JOIN gifts USING(gid) WHERE cid=? AND status='ACTIVE'", cid
            ):
                data[(r[group] if group else title, r.currency)].append(r.price)
            lines = [f"{title} · ID {cid}\nВыборка · минимум / медиана / число"]
            for (label, c), vals in data.items():
                low, mid, n = stats(vals)
                lines.append(f"{label or '—'} · {c} {fmt(low)} / {fmt(mid)} / {n}")
            if not group:
                measured = json.loads(await db.get(f"market:{cid}", "{}"))
                if measured.get("issued"):
                    lines.append(
                        f"Апгрейдов в коллекции · {measured['issued']} · {stamp(measured['at'])} UTC"
                    )
                for x in await db.rows(
                    "SELECT currency,min(floor) low FROM collection_snapshots WHERE cid=? AND at>=? GROUP BY currency",
                    cid,
                    now() - 86400,
                ):
                    lines.append(f"Минимум 24 ч · {fmt(x.low)} {x.currency}")
            p = int(arg.partition(":")[2] or 0)
            b = []
            pagination(b, f"{cmd}:{cid}", p, len(lines) - 1, 12)
            return "\n".join([lines[0]] + lines[1 + p * 12 : 13 + p * 12]), b + (
                [("Назад", f"detail:{cid}")]
                if group
                else [
                    ("Убрать из избранного" if fav else "В избранное", f"star:{cid}"),
                    ("Модели", f"model:{cid}"),
                    ("Фоны", f"background:{cid}"),
                    ("Назад", "cat"),
                ]
            )
        if cmd == "personal":
            n = sum(cid not in muted for cid in await catalog(db))
            today = now() // 86400 * 86400
            hits = await db.val(
                "SELECT count(*) FROM notifications JOIN events USING(eid) WHERE uid=? AND at>=? AND kind IN ('CHEAPEST','UPGRADE','PRICE_DROP','DEAL')",
                u,
                today,
            )
            changes = await db.rows(
                "SELECT title,num,currency,previous,price FROM listings JOIN gifts USING(gid) JOIN collections USING(cid) WHERE changed IS NOT NULL AND price<previous ORDER BY changed DESC LIMIT 6"
            )
            return (
                f"Коллекции {n}\nОбнаружено сегодня (UTC) {hits}\nПоследние снижения\n"
                + "\n".join(
                    f"{x.title} #{x.num} · {fmt(x.previous)} → {fmt(x.price)} {x.currency}"
                    for x in changes
                ),
                home,
            )
        if cmd == "history":
            p = int(arg or 0)
            query = self.search.get((u, cmd), "")
            # Keep the page boundaries fixed while new listings arrive.
            if not arg or u not in self.history_anchor:
                self.history_anchor[u] = await db.val(
                    "SELECT coalesce(max(nid),0) FROM notifications WHERE uid=?", u
                )
            rows = await db.rows(
                """SELECT n.body,n.status,g.link,g.num,c.title FROM notifications n JOIN events USING(eid)
                LEFT JOIN gifts g USING(gid) JOIN collections c ON c.cid=coalesce(events.collection_id,g.cid)
                WHERE n.uid=? AND events.kind IN ('CHEAPEST','PRICE_DROP','UPGRADE','DEAL') AND n.nid<=? AND instr(casefold(n.body),?)>0 ORDER BY n.nid DESC LIMIT 4 OFFSET ?""",
                u,
                self.history_anchor[u],
                query,
                p * 3,
            )
            b = [
                ("Сначала · обновить", "history"),
                ("Поиск", "search:history"),
                ("Все", "reset:history"),
            ]
            b.extend((f"🎁 {x.title or 'Подарок'} #{x.num}", x.link) for x in rows[:3] if x.link)
            pagination(b, cmd, p, p * 3 + len(rows), 3)
            labels = {
                "history": "Только в истории",
                "sent": "Отправлено",
                "pending": "В очереди",
                "failed": "Ошибка доставки",
            }
            return "\n\n".join(
                f"{labels.get(x.status, x.status)} · {x.body[:1150]}" for x in rows[:3]
            ) or "История пуста", b + home
        raise ValueError
