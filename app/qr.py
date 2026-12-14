"""Render short-lived Telegram login codes only in a local Windows window."""

import asyncio
from contextlib import suppress
from getpass import getpass

from telethon import errors


async def login(api):
    import tkinter as tk

    import qrcode

    await api.connect()
    if await api.is_user_authorized():
        return True
    window = tk.Tk()
    window.title("Gift Radar · Вход в Telegram")
    window.configure(bg="white")
    window.resizable(False, False)
    tk.Label(
        window,
        text="Telegram на телефоне → Настройки → Устройства\nПодключить устройство",
        font=("Segoe UI", 12),
        bg="white",
        pady=12,
    ).pack()
    canvas = tk.Canvas(window, width=340, height=340, bg="white", highlightthickness=0)
    canvas.pack(padx=16)
    phone = asyncio.Event()
    window.protocol("WM_DELETE_WINDOW", phone.set)
    tk.Button(window, text="Войти по номеру телефона", command=phone.set).pack(pady=14)
    window.update()
    password_required = False
    try:
        for _ in range(5):
            code = await api.qr_login()
            qr = qrcode.QRCode(border=4)
            qr.add_data(code.url)
            matrix = qr.get_matrix()
            size = 340 // len(matrix)
            margin = (340 - size * len(matrix)) // 2
            canvas.delete("all")
            for y, row in enumerate(matrix):
                for x, black in enumerate(row):
                    if black:
                        left, top = margin + x * size, margin + y * size
                        canvas.create_rectangle(
                            left, top, left + size, top + size, fill="black", outline=""
                        )
            pending = asyncio.create_task(code.wait())
            try:
                await asyncio.sleep(0)
                while not pending.done():
                    window.update()
                    if phone.is_set():
                        return False
                    await asyncio.sleep(0.05)
                await pending
                return True
            except TimeoutError:
                continue
            except errors.SessionPasswordNeededError:
                password_required = True
                break
            finally:
                if not pending.done():
                    pending.cancel()
                    with suppress(asyncio.CancelledError):
                        await pending
    finally:
        window.destroy()
    if password_required:
        await api.sign_in(password=getpass("Пароль двухэтапной проверки Telegram → "))
        return True
    print("Время QR-кода истекло. Продолжите по номеру или заново запустите telegram.bat.")
    return False
