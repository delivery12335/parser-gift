import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine


class SQL:
    def __init__(self, conn):
        self.conn = conn

    async def do(self, q, *args):
        return await self.conn.exec_driver_sql(q, args)

    async def batch(self, q, rows):
        if rows:
            await self.conn.exec_driver_sql(q, rows)

    async def rows(self, q, *args):
        return (await self.do(q, *args)).mappings().all()

    async def one(self, q, *args):
        return (await self.do(q, *args)).mappings().first()

    async def val(self, q, *args):
        return (await self.do(q, *args)).scalar()

    async def get(self, k, default=0):
        return await self.val("SELECT value FROM system_settings WHERE key=?", k) or default

    async def put(self, k, v):
        await self.do("INSERT OR REPLACE INTO system_settings VALUES (?,?)", k, str(v))

    async def user(self, u):
        await self.do("INSERT OR IGNORE INTO users VALUES (?)", u)
        await self.do("INSERT OR IGNORE INTO user_settings(uid) VALUES (?)", u)
        return await self.one("SELECT * FROM user_settings WHERE uid=?", u)


class StorageService:
    def __init__(self, url):
        self.lock = asyncio.Lock()
        self.engine = create_async_engine(url)

        @event.listens_for(self.engine.sync_engine, "connect")
        def configure(db, _):
            db.create_function("casefold", 1, str.casefold)
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA journal_mode=WAL")

    async def init(self, source):
        Path(self.engine.url.database).parent.mkdir(parents=True, exist_ok=True)

        def migrate(c):
            cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
            cfg.attributes["connection"] = c
            command.upgrade(cfg, "head")

        async with self.engine.begin() as c:
            await c.run_sync(migrate)
        async with self.tx() as db:
            if await db.get("source", source) != source:
                raise ValueError("Неверный источник базы")
            await db.put("source", source)

    @asynccontextmanager
    async def tx(self):
        async with self.lock, self.engine.begin() as c:
            yield SQL(c)

    async def close(self):
        await self.engine.dispose()
