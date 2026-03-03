import tempfile
from pathlib import Path

import pytest

from shepherd.memory.kv import FactStore


@pytest.fixture
async def store():
    with tempfile.TemporaryDirectory() as tmp:
        s = FactStore(Path(tmp) / "test_facts.sqlite")
        await s.init_db()
        yield s
        await s.close()


async def test_set_and_get(store: FactStore):
    await store.set("preference:color", "blue")
    assert await store.get("preference:color") == "blue"


async def test_get_missing_key(store: FactStore):
    assert await store.get("nonexistent") is None


async def test_overwrite_key(store: FactStore):
    await store.set("key", "v1")
    await store.set("key", "v2")
    assert await store.get("key") == "v2"


async def test_delete(store: FactStore):
    await store.set("key", "value")
    assert await store.delete("key") is True
    assert await store.get("key") is None


async def test_delete_nonexistent(store: FactStore):
    assert await store.delete("nope") is False


async def test_list_keys(store: FactStore):
    await store.set("preference:color", "blue")
    await store.set("preference:food", "pizza")
    await store.set("contact:alice", "alice@example.com")
    keys = await store.list_keys("preference:")
    assert keys == ["preference:color", "preference:food"]


async def test_list_keys_empty(store: FactStore):
    keys = await store.list_keys("nothing:")
    assert keys == []


async def test_fts_search(store: FactStore):
    await store.set("preference:food", "I love pizza and pasta")
    await store.set("preference:color", "My favorite color is blue")
    await store.set("contact:pizza-place", "Best Pizza 555-1234")
    results = await store.search("pizza")
    assert len(results) >= 2
    keys = [r[0] for r in results]
    assert "preference:food" in keys
    assert "contact:pizza-place" in keys


async def test_fts_search_empty(store: FactStore):
    results = await store.search("nonexistent")
    assert results == []
