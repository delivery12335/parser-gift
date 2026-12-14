"""First-run configuration for the live Telegram client."""

import os
import re
from getpass import getpass
from pathlib import Path
from tempfile import NamedTemporaryFile

from aiogram import Bot
from aiogram.exceptions import TelegramUnauthorizedError
from aiogram.utils.token import TokenValidationError
from dotenv import dotenv_values
from telethon import errors

from .config import Settings
from .providers import client


def save_config(cfg, path):
    values = {
        "TELEGRAM_API_ID": str(cfg.telegram_api_id),
        "TELEGRAM_API_HASH": cfg.telegram_api_hash.get_secret_value(),
        "BOT_TOKEN": cfg.bot_token.get_secret_value(),
        "ADMIN_IDS": cfg.admin_ids,
        "MOCK_MODE": "false",
    }
    for key, value in values.items():
        if not re.fullmatch(r"[A-Za-z0-9_ :,\-]+", value):
            raise ValueError(key)
    # Preserve comments and unrelated settings in an existing demo configuration.
    old = path if path.exists() else Path(".env.example")
    lines = old.read_text(encoding="utf-8-sig").splitlines() if old.exists() else []
    lines = [line for line in lines if line.partition("=")[0].strip().upper() not in values]
    lines.extend(f"{k}={v}" for k, v in values.items())
    with NamedTemporaryFile(dir=path.parent, prefix=".env.", delete=False) as file:
        temp = Path(file.name)
    try:
        temp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if not values.items() <= dotenv_values(temp).items():
            raise ValueError("Проверьте формат .env")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


async def configure(cfg: Settings):
    path = Path(".env")
    if (
        not cfg.mock_mode
        and cfg.admin_ids
        and cfg.bot_token.get_secret_value()
        and cfg.telegram_api_id
        and cfg.telegram_api_hash.get_secret_value()
    ):
        cfg.check()
        return cfg
    print("Gift Radar · подключение к Telegram\nВвод секретов скрыт. Для отмены нажмите Ctrl+C.")
    if (
        path.exists()
        and (cfg.admin_ids or cfg.bot_token.get_secret_value())
        and input("Обновить параметры Telegram в .env? [y/N] ").lower() != "y"
    ):
        return None
    token = (
        cfg.bot_token.get_secret_value()
        or getpass("Вставьте новый токен от @BotFather и нажмите Enter → ").strip()
    )
    try:
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
            raise TokenValidationError("Invalid token")
        async with Bot(token) as bot:
            identity = await bot.get_me()
    except (TokenValidationError, TelegramUnauthorizedError):
        print("Токен не принят. Скопируйте его целиком из @BotFather.")
        raise
    print(f"Бот @{identity.username} · https://t.me/{identity.username}")
    if not cfg.telegram_api_id or not cfg.telegram_api_hash.get_secret_value():
        print("Для реальных объявлений нужны данные из https://my.telegram.org → API development tools.")
    api_id = str(cfg.telegram_api_id) if cfg.telegram_api_id else input("App api_id → ").strip()
    api_hash = cfg.telegram_api_hash.get_secret_value() or getpass("App api_hash → ").strip()
    if (
        not api_id.isascii()
        or not api_id.isdecimal()
        or not 0 < int(api_id) < 2**31
        or not re.fullmatch(r"[a-fA-F0-9]{32}", api_hash)
    ):
        print("Проверьте api_id (число) и api_hash (32 символа).")
        raise ValueError("API")
    cfg.telegram_api_id = int(api_id)
    cfg.telegram_api_hash = api_hash
    cfg.bot_token = token
    cfg.mock_mode = False
    use_qr = os.name == "nt"
    api = client(cfg, receive_updates=use_qr)
    api.session.save_entities = False
    try:
        signed_in = False
        if use_qr:
            from .qr import login

            try:
                signed_in = await login(api)
            except ImportError:
                print("QR недоступен. Войдите по номеру телефона.")
        if not signed_in:
            await api.start(
                phone=lambda: input("Ваш номер Telegram с кодом страны → ").strip(),
                code_callback=lambda: getpass("Код входа Telegram → ").strip(),
                password=lambda: getpass("Пароль двухэтапной проверки Telegram → "),
            )
        user = await api.get_me()
        if not user or user.bot:
            raise ValueError("Требуется личный аккаунт")
    except errors.FloodWaitError as exc:
        print(f"Telegram просит подождать {exc.seconds} секунд.")
        raise
    finally:
        await api.disconnect()
    if cfg.admin_ids and user.id not in cfg.admins:
        print("В .env указан другой администратор. Настройки оставлены без изменений.")
        raise ValueError("ADMIN_IDS")
    cfg.admin_ids = cfg.admin_ids or str(user.id)
    cfg.check()
    save_config(cfg, path)
    print(f"Готово. Откройте https://t.me/{identity.username} → /start. Настройка цены — /price.")
    return cfg
