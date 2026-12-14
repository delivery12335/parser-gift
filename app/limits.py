"""Price control for the Telegram menu. NULL means unlimited, zero mutes a currency."""

from bisect import bisect_left, bisect_right

from .domain import amount, fmt
from .providers import N

STEPS = {
    "TON": (1, 5, 10, 25, 50, 100),
    "Stars": (100, 250, 500, 1000, 2500, 5000),
}
COLUMNS = {"TON": "max_ton", "Stars": "max_stars"}


STARS_TARGET = 200
DISCOUNT = 30
MODES = {
    "both": f"До {STARS_TARGET} ⭐ или на {DISCOUNT}% ниже Floor",
    "fixed": f"Только до {STARS_TARGET} ⭐",
    "discount": f"Только на {DISCOUNT}% ниже Floor",
    "all": "Все минимумы и снижения",
}


def mode_panel(prefs, currency):
    if currency not in STEPS:
        raise ValueError
    text = (
        "⚡ Когда присылать подарок\n\n"
        f"⭐ Цена до {STARS_TARGET} Stars включительно.\n"
        f"📉 Цена хотя бы на {DISCOUNT}% ниже Floor в Stars или TON. "
        "Floor — самая низкая цена среди остальных подарков коллекции в той же валюте.\n\n"
        "При совпадении двух условий придёт одна карточка. "
        "Лимиты валют действуют дополнительно. Апгрейды приходят отдельно.\n\n" + summary(prefs)
    )
    buttons = [
        (("✓ " if k == prefs.price_mode else "") + label, f"mode:{currency}:{k}")
        for k, label in MODES.items()
    ]
    return text, buttons + [("‹ Лимиты цены", f"price:{currency}")]


async def save_mode(db, prefs, mode):
    if mode not in MODES:
        raise ValueError
    if prefs.price_mode != mode:
        await db.do("UPDATE user_settings SET price_mode=? WHERE uid=?", mode, prefs.uid)
        # Never drain the previous mode's backlog into the new feed.
        await db.do(
            """UPDATE notifications SET status='history'
            WHERE uid=? AND status IN ('pending','failed')
            AND EXISTS (SELECT 1 FROM events e WHERE e.eid=notifications.eid
                        AND e.kind IN ('PRICE_DROP','CHEAPEST','DEAL'))""",
            prefs.uid,
        )
    return await db.user(prefs.uid)


def ceiling(prefs, currency):
    return prefs[COLUMNS[currency]]


def accepts(prefs, currency, price):
    if currency is None:
        return True
    cap = ceiling(prefs, currency)
    return cap is None or (price is not None and 0 < price <= cap)


def label(limit):
    if limit is None:
        return "без лимита"
    return f"до {fmt(limit)}" if limit else "выкл."


def summary(prefs):
    return "   ·   ".join(f"{c} {label(ceiling(prefs, c))}" for c in STEPS)


def parse_limit(currency, raw):
    price = amount(raw.strip().replace(",", "."))
    if not price or (currency == "Stars" and price % N):
        raise ValueError
    return price


def move(currency, current, action):
    steps = [x * N for x in STEPS[currency]]
    if action == "none":
        return None
    if action == "off":
        return 0
    if action == "minus":
        if current is not None and current <= steps[0]:
            return current
        return steps[-1] if current is None else steps[max(0, bisect_left(steps, current) - 1)]
    if action == "plus":
        if current is None:
            return None
        return (steps + [None])[bisect_right(steps, current)]
    if action not in {str(x) for x in STEPS[currency]}:
        raise ValueError
    return int(action) * N


async def save(db, u, currency, price):
    column = COLUMNS[currency]
    await db.do(f"UPDATE user_settings SET {column}=? WHERE uid=?", price, u)
    if price is not None:
        # An older queued message may predate the snapshot column. Never infer its price
        # from a newer listing or from the text of the notification.
        await db.do(
            """UPDATE notifications SET status='history'
            WHERE uid=? AND status IN ('pending','failed')
            AND (observed_price IS NULL OR observed_price>?)
            AND EXISTS(SELECT 1 FROM events e WHERE e.eid=notifications.eid AND e.currency=?
                       AND e.kind IN ('PRICE_DROP','CHEAPEST','DEAL'))""",
            u,
            price,
            currency,
        )
    return await db.user(u)


def panel(prefs, currency):
    limit = ceiling(prefs, currency)
    other = "Stars" if currency == "TON" else "TON"
    steps = STEPS[currency]
    ticks = [x * N for x in steps]
    if limit is None:
        marker = 2 * len(ticks)
    elif not limit:
        marker = None
    else:
        index = bisect_left(ticks, limit)
        marker = 2 * index if limit in ticks else max(0, 2 * index - 1)
    track = "".join(
        "●" if i == marker else "━" if marker is not None and i < marker else "─"
        for i in range(2 * len(ticks) + 1)
    )
    body = f"Лимит цены · {currency}\n"
    if limit == 0:
        body += f"Уведомления в {currency} выключены.\nВыбери сумму, чтобы включить их снова."
    else:
        body += (
            "Без верхнего лимита"
            if limit is None
            else f"Подарки до {fmt(limit)} {currency} включительно"
        )
        body += f"\n{steps[0]}  {track}  ∞"
    body += f"\n\n{other} · {label(ceiling(prefs, other))}"
    body += f"\n\n⚡ {MODES[prefs.get('price_mode', 'all')]}\nИзменения сохраняются сразу."

    def step_label(action):
        target = move(currency, limit, action)
        if target == limit:
            return "−" if action == "minus" else "+"
        return (
            ("‹ " if action == "minus" else "")
            + ("∞" if target is None else fmt(target))
            + (" ›" if action == "plus" else "")
        )

    buttons = [
        (("✓ " if c == currency else "") + ("💎 TON" if c == "TON" else "⭐ Stars"), f"price:{c}")
        for c in STEPS
    ]
    buttons.extend((("✓ " if limit == x * N else "") + str(x), f"tick:{currency}:{x}") for x in steps)
    buttons.extend(
        [
            (step_label("minus"), f"step:{currency}:minus"),
            ("Своя сумма", f"exact:{currency}"),
            (step_label("plus"), f"step:{currency}:plus"),
            (("✓ " if limit is None else "") + "Без лимита", f"cap:{currency}:none"),
            (("✓ Выкл." if limit == 0 else "Выключить") + f" {currency}", f"cap:{currency}:off"),
            ("⚡ Когда уведомлять", f"mode:{currency}"),
            ("‹ Меню", "home"),
            ("Показать подарки", f"lowest:{currency}:0"),
        ]
    )
    return body, buttons
