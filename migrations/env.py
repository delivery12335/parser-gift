from pathlib import Path

from alembic import context
from sqlalchemy import create_engine

from app.config import Settings

Path("data").mkdir(exist_ok=True)


def run(c):
    context.configure(connection=c)
    with context.begin_transaction():
        context.run_migrations()


if "connection" in context.config.attributes:
    run(context.config.attributes["connection"])
else:
    with create_engine(Settings().url.replace("+aiosqlite", "")).begin() as c:
        run(c)
