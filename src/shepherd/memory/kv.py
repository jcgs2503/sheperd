import logging
from pathlib import Path
from time import time

import aiosqlite

log = logging.getLogger(__name__)

SCHEMA = """\
CREATE TABLE IF NOT EXISTS facts (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(
    key, value, content=facts, content_rowid=rowid
);
CREATE TRIGGER IF NOT EXISTS facts_ai AFTER INSERT ON facts BEGIN
    INSERT INTO facts_fts(rowid, key, value) VALUES (new.rowid, new.key, new.value);
END;
CREATE TRIGGER IF NOT EXISTS facts_ad AFTER DELETE ON facts BEGIN
    INSERT INTO facts_fts(facts_fts, rowid, key, value)
        VALUES('delete', old.rowid, old.key, old.value);
END;
CREATE TRIGGER IF NOT EXISTS facts_au AFTER UPDATE ON facts BEGIN
    INSERT INTO facts_fts(facts_fts, rowid, key, value)
        VALUES('delete', old.rowid, old.key, old.value);
    INSERT INTO facts_fts(rowid, key, value) VALUES (new.rowid, new.key, new.value);
END;
"""


class FactStore:
    """Flat KV with full-text search. ~100-500 personal facts."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        self._db: aiosqlite.Connection | None = None

    async def init_db(self) -> None:
        Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(self._db_path)
        await self._db.executescript(SCHEMA)
        await self._db.commit()

    async def close(self) -> None:
        if self._db:
            await self._db.close()
            self._db = None

    async def get(self, key: str) -> str | None:
        assert self._db is not None
        cursor = await self._db.execute("SELECT value FROM facts WHERE key = ?", (key,))
        row = await cursor.fetchone()
        return row[0] if row else None

    async def set(self, key: str, value: str) -> None:
        assert self._db is not None
        await self._db.execute(
            "INSERT OR REPLACE INTO facts (key, value, updated_at) VALUES (?, ?, ?)",
            (key, value, time()),
        )
        await self._db.commit()

    async def delete(self, key: str) -> bool:
        assert self._db is not None
        cursor = await self._db.execute("DELETE FROM facts WHERE key = ?", (key,))
        await self._db.commit()
        return cursor.rowcount > 0

    async def list_keys(self, prefix: str = "") -> list[str]:
        assert self._db is not None
        cursor = await self._db.execute(
            "SELECT key FROM facts WHERE key LIKE ? ORDER BY key",
            (f"{prefix}%",),
        )
        rows = await cursor.fetchall()
        return [row[0] for row in rows]

    async def search(self, query: str, limit: int = 10) -> list[tuple[str, str]]:
        assert self._db is not None
        cursor = await self._db.execute(
            "SELECT f.key, f.value FROM facts_fts fts "
            "JOIN facts f ON f.rowid = fts.rowid "
            "WHERE facts_fts MATCH ? "
            "ORDER BY rank "
            "LIMIT ?",
            (query, limit),
        )
        rows = await cursor.fetchall()
        return [(row[0], row[1]) for row in rows]
