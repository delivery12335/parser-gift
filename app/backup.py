import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.engine import make_url

from .config import Settings


def backup(url):
    src = Path(make_url(url).database).resolve(strict=True)
    dest = src.parent / "backups" / (src.stem + datetime.now(UTC).strftime("-%Y%m%d-%H%M%S-%f.db"))
    dest.parent.mkdir(exist_ok=True)
    with (
        closing(sqlite3.connect(src.as_uri() + "?mode=ro", uri=True)) as reader,
        closing(sqlite3.connect(dest)) as writer,
    ):
        reader.backup(writer)
        if writer.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("Integrity check failed")
    return dest


if __name__ == "__main__":
    print(backup(Settings().url))
