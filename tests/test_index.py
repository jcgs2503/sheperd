import tempfile
from pathlib import Path

import pytest

from shepherd.toolkit.index import ToolIndex


@pytest.fixture
async def index():
    with tempfile.TemporaryDirectory() as tmp:
        idx = ToolIndex(Path(tmp) / "test_tools.sqlite")
        await idx.init_db()
        yield idx
        await idx.close()


SAMPLE_TOOLS = [
    {
        "name": "send_email",
        "description": "Send an email to a recipient with subject and body",
        "inputSchema": {"type": "object", "properties": {"to": {"type": "string"}}},
    },
    {
        "name": "search_email",
        "description": "Search inbox for emails matching a query",
        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}},
    },
    {
        "name": "list_events",
        "description": "List upcoming calendar events",
        "inputSchema": {"type": "object", "properties": {"days": {"type": "integer"}}},
    },
]


async def test_index_and_search(index: ToolIndex):
    await index.index_server("gmail", SAMPLE_TOOLS[:2])
    await index.index_server("calendar", SAMPLE_TOOLS[2:])

    results = await index.search("email")
    assert len(results) >= 1
    names = [r["name"] for r in results]
    assert "send_email" in names or "search_email" in names


async def test_search_returns_schema(index: ToolIndex):
    await index.index_server("gmail", SAMPLE_TOOLS[:1])
    results = await index.search("send")
    assert len(results) == 1
    assert results[0]["server"] == "gmail"
    assert "properties" in results[0]["inputSchema"]


async def test_search_empty(index: ToolIndex):
    results = await index.search("nonexistent")
    assert results == []


async def test_reindex_replaces(index: ToolIndex):
    await index.index_server("gmail", SAMPLE_TOOLS[:2])
    # Re-index with only one tool
    await index.index_server("gmail", SAMPLE_TOOLS[:1])
    results = await index.search("search inbox")
    # search_email should be gone
    names = [r["name"] for r in results]
    assert "search_email" not in names
