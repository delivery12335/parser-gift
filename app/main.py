import argparse
import asyncio
import json
import logging
import signal
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .bot import Console, NotificationService, TelegramBot
from .config import Settings
from .db import StorageService
from .menu import Menu
from .providers import MockMarketplaceProvider, TelegramMarketplaceProvider, client
from .scanner import ScannerService, now


def logs(cfg):
    Path("logs").mkdir(exist_ok=True)
    handler = RotatingFileHandler(
        "logs/radar.log", maxBytes=1000000, backupCount=3, encoding="utf8", delay=True
    )

    class Safe(logging.Formatter):
        def format(self, r):
            return json.dumps(
                {
                    "at": now(),
                    "level": r.levelname,
                    "component": r.name,
                    "message": r.getMessage() if r.name == "radar" else "library event",
                },
                ensure_ascii=False,
            )

    handler.setFormatter(Safe())
    logging.basicConfig(level=cfg.log_level, handlers=[handler], force=True)


async def loop(s, fn, seconds):
    while True:
        try:
            await fn()
        except Exception as e:  # noqa: BLE001 - isolate scheduled jobs, propagate cancellation
            s.health.error(e)
            await asyncio.sleep(5)
        await asyncio.sleep(seconds)


async def seed(store):
    async with store.tx() as db:
        await db.user(1)


async def terminal(menu, stop):
    key, value = "home", None
    while not stop.is_set():
        body, b = await menu.handle(1, key, value)
        print(
            "\n" + body + "\n" + "   ".join(f"[{i + 1}] {x}" for i, (x, _) in enumerate(b)), flush=True
        )
        try:
            if sys.platform == "win32":
                import msvcrt

                print("> ", end="", flush=True)
                value = ""
                while not stop.is_set():
                    if not msvcrt.kbhit():
                        await asyncio.sleep(0.08)
                        continue
                    ch = msvcrt.getwch()
                    if ch == "\r":
                        break
                    if ch == "\b":
                        if value:
                            value = value[:-1]
                            print("\b \b", end="", flush=True)
                    elif ch.isprintable():
                        value += ch
                        print(ch, end="", flush=True)
                print()
            else:
                future = asyncio.get_running_loop().create_future()
                loop = asyncio.get_running_loop()

                def read(loop=loop, future=future):
                    loop.remove_reader(sys.stdin)
                    future.set_result(sys.stdin.readline())

                loop.add_reader(sys.stdin, read)
                value = (await future).strip()
        except EOFError:
            return
        if value == "/exit":
            stop.set()
            return
        if value.startswith("/") and value[1:].isdigit() and 1 <= int(value[1:]) <= len(b):
            key = b[int(value[1:]) - 1][1]
        else:
            key = "input"


async def run(cfg, once=False, stop=None):
    cfg.check()
    stop = stop or asyncio.Event()
    store = StorageService("sqlite+aiosqlite:///:memory:" if once else cfg.url)
    provider = MockMarketplaceProvider() if cfg.mock_mode else TelegramMarketplaceProvider(cfg)
    s = ScannerService(cfg, store, provider)
    menu = Menu(s)
    bot = Console() if cfg.offline else TelegramBot(menu)
    notifications = NotificationService(s, bot)
    tasks = []
    try:
        await store.init(s.source)
        # Old rule definitions stay in the database for rollback, never for delivery.
        async with store.tx() as db:
            await db.do("UPDATE filters SET enabled=0 WHERE enabled=1")
            await db.do("""UPDATE notifications SET status='history' WHERE status='pending'
                AND eid IN (SELECT eid FROM events WHERE kind NOT IN ('CHEAPEST','UPGRADE','PRICE_DROP','DEAL'))""")
        if cfg.offline:
            await seed(store)
            print(
                "ДЕМО · проверка в памяти"
                if once
                else "ДЕМО · локальная база · /1 для первой кнопки, /exit для выхода",
                flush=True,
            )
        else:
            print("Gift Radar · " + s.source + " · /start в личном чате", flush=True)
        if once:
            await s.refresh()
            for _ in range(3):
                await s.scan(1)
                for _ in range(5):
                    await notifications.deliver()
            print((await menu.handle(1, "personal"))[0])
            return

        async def maintain():
            async with store.tx() as db:
                due = int(await db.get("clean"))
            if due <= now():
                await s.cleanup()

        jobs = [
            loop(s, s.cycle, 0.4),
            loop(s, notifications.deliver, 1.1),
            loop(s, maintain, 3600),
            stop.wait(),
        ]
        if not cfg.offline:
            jobs.append(bot.poll())
        elif sys.stdin.isatty():
            jobs.append(terminal(menu, stop))
        tasks = [asyncio.create_task(job) for job in jobs]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            t.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await provider.close()
        if not cfg.offline:
            await bot.bot.session.close()
        await store.close()


async def main():
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--demo", action="store_true")
    modes.add_argument("--login", action="store_true")
    modes.add_argument("--telegram", action="store_true")
    args = parser.parse_args()
    cfg = Settings(mock_mode=True, bot_token="") if args.demo else Settings()
    logs(cfg)
    if args.telegram or (not args.login and not cfg.mock_mode and not cfg.bot_token.get_secret_value()):
        from .setup import configure

        cfg = await configure(cfg)
        if cfg is None:
            return
    if args.login:
        if args.demo or not cfg.telegram_api_id or not cfg.telegram_api_hash.get_secret_value():
            raise ValueError("API credentials required")
        api = client(cfg)
        try:
            await api.start()
        finally:
            await api.disconnect()
        return
    stop = asyncio.Event()
    if sys.platform != "win32":
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    await run(cfg, args.demo, stop)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Остановлено")
    except Exception as e:  # noqa: BLE001 - redact credentials at the CLI boundary
        print("Ошибка запуска", type(e).__name__, "· проверьте .env, доступ к базе и авторизацию")
        sys.exit(1)
