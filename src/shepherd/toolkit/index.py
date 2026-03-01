import json
import logging
from pathlib import Path

import aiosqlite

log = logging.getLogger(__name__)

INDEX_SCHEMA = """\
CREATE TABLE IF NOT EXISTS tools (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    server TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    schema_json TEXT NOT NULL,
    UNIQUE(server, name)
);
CREATE VIRTUAL TABLE IF NOT EXISTS tools_fts USING fts5(
    name, description, content=tools, content_rowid=id
);
CREATE TRIGGER IF NOT EXISTS tools_ai AFTER INSERT ON tools BEGIN
    INSERT INTO tools_fts(rowid, name, description)
        VALUES (new.id, new.name, new.description);
END;
CREATE TRIGGER IF NOT EXISTS tools_ad AFTER DELETE ON tools BEGIN
    INSERT INTO tools_fts(tools_fts, rowid, name, description)
        VALUES('delete', old.id, old.name, old.description);
END;
CREATE TRIGGER IF NOT EXISTS tools_au AFTER UPDATE ON tools BEGIN
    INSERT INTO tools_fts(tools_fts, rowid, name, description)
        VALUES('delete', old.id, old.name, old.description);
    INSERT INTO tools_fts(rowid, name, description)
        VALUES (new.id, new.name, new.description);
END;
"""


class ToolIndex:
    """FTS5-backed tool schema search."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        self._db: aiosqlite.Connection | None = None

    async def init_db(self) -> None:
        Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(self._db_path)
        await self._db.executescript(INDEX_SCHEMA)
        await self._db.commit()

    async def close(self) -> None:
        if self._db:
            await self._db.close()
            self._db = None

    async def index_server(self, server_name: str, tools: list[dict]) -> None:
        """Index all tools from an MCP server. Replaces existing entries for the server."""
        assert self._db is not None
        # Clear existing tools for this server
        await self._db.execute("DELETE FROM tools WHERE server = ?", (server_name,))
        for tool in tools:
            await self._db.execute(
                "INSERT INTO tools (server, name, description, schema_json) VALUES (?, ?, ?, ?)",
                (
                    server_name,
                    tool["name"],
                    tool.get("description", ""),
                    json.dumps(tool.get("inputSchema", {})),
                ),
            )
        await self._db.commit()
        log.info("Indexed %d tools for server '%s'", len(tools), server_name)

    async def search(self, query: str, limit: int = 5) -> list[dict]:
        """BM25 search over tool names and descriptions."""
        assert self._db is not None
        cursor = await self._db.execute(
            "SELECT t.server, t.name, t.description, t.schema_json "
            "FROM tools_fts fts "
            "JOIN tools t ON t.id = fts.rowid "
            "WHERE tools_fts MATCH ? "
            "ORDER BY rank "
            "LIMIT ?",
            (query, limit),
        )
        rows = await cursor.fetchall()
        return [
            {
                "server": row[0],
                "name": row[1],
                "description": row[2],
                "inputSchema": json.loads(row[3]),
            }
            for row in rows
        ]
