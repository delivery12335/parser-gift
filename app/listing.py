"""Single listing presentation. Owner information never enters the database."""

import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from html import escape

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions

from .market import TITLES


def rarity_text(value):
    if isinstance(value, int):
        return f" ({Decimal(value) / 10}%)"
    if value:
        return f" ({escape(str(value))})"
    return ""


def price_text(row):
    price = next((line[5:] for line in row.body.splitlines() if line.startswith("Цена ")), "—")
    current, arrow, previous = price.partition(" ← ")
    if arrow:
        price = f"{previous} → {current}"
    return escape(price.replace(" Stars", " ⭐").replace(" · ", "  ·  "))


def heading(row):
    if getattr(row, "priority", 0):
        return "⚡ Снижение цены" if row.kind == "PRICE_DROP" else TITLES["DEAL"]
    return TITLES[row.kind]


def listing_card(row, owner=None, siblings=()):
    name = escape(f"{row.title or row.cid} #{row.num or '—'}")
    link = row.link
    if not link or not re.fullmatch(r"https://t\.me/nft/[A-Za-z0-9_]{1,100}-[0-9]+", link):
        raise ValueError("Invalid gift link")
    # The stored message contains the price snapshot from discovery, not a later price.
    rarity = json.loads(row.rarity or "{}")
    lines = [
        f"<b>{heading(row)}</b>",
        "",
        f'🎁 <a href="{link}"><b>{name}</b></a>',
        "💰 <b>" + price_text(row) + "</b>",
        "",
        f"🍀 Модель: <b>{escape(row.model or '—')}</b>{rarity_text(rarity.get('model'))}",
        f"🎨 Фон: {escape(row.background or '—')} · Узор: {escape(row.symbol or '—')}",
    ]
    if row.kind in TITLES:
        details = []
        for item in (row, *siblings):
            if item is not row:
                details.append(f"\n<b>{heading(item)}</b>\n💰 <b>{price_text(item)}</b>")
            details.extend(
                escape(line)
                for line in item.body.splitlines()[3:]
                if line.startswith(("⚡ ", "Floor без подарка ", "🏷 ", "📉 ", "Минимум без подарка "))
            )
        lines[4:4] = details
    buttons = []
    if owner and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", owner[0]):
        username, premium = owner
        lines.extend(["", f"👤 Владелец: @{username}"])
        if premium:
            lines.append("⭐ С Premium")
        buttons.append(
            [InlineKeyboardButton(text="💬 Написать владельцу", url=f"https://t.me/{username}")]
        )
    else:
        buttons.append([InlineKeyboardButton(text="Показать подарок", url=link)])
    stamp = datetime.fromtimestamp(row.at, UTC).astimezone()
    lines.extend(["", f"🕒 Обнаружено {stamp:%d.%m.%Y %H:%M:%S}"])
    return {
        "text": "\n".join(lines),
        "parse_mode": "HTML",
        "link_preview_options": LinkPreviewOptions(
            url=link, is_disabled=False, prefer_large_media=True, show_above_text=False
        ),
        "reply_markup": InlineKeyboardMarkup(inline_keyboard=buttons),
    }
