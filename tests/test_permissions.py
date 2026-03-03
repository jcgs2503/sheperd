"""Tier 1 permission enforcement tests — CRITICAL safety tests."""

import pytest

from shepherd.trigger.permissions import Permissions
from shepherd.toolkit.proxy import ToolkitProxy


class MockMCPConnection:
    """Mock MCP connection that returns a fixed result."""

    def __init__(self, result: dict | None = None) -> None:
        self.result = result or {"status": "ok"}
        self.calls: list[tuple[str, dict]] = []

    async def call_tool(self, tool: str, arguments: dict) -> dict:
        self.calls.append((tool, arguments))
        return self.result


def _make_proxy(servers: dict[str, MockMCPConnection] | None = None) -> ToolkitProxy:
    if servers is None:
        servers = {"gmail": MockMCPConnection(), "calendar": MockMCPConnection()}
    return ToolkitProxy(servers)


# --- The 7 CRITICAL safety tests ---


async def test_server_not_in_scope_is_denied():
    """Tool call to unlisted server returns permission error."""
    proxy = _make_proxy()
    perms = Permissions(
        allowed_servers=frozenset({"calendar"}),
        allowed_tools=None,
        max_tool_calls=10,
    )
    result = await proxy.handle_tool_call("gmail", "search", {}, perms, "t1")
    assert "DENIED" in result["error"]
    assert "server" in result["error"]


async def test_wildcard_allows_all_servers():
    """Permissions with {"*"} allow any server."""
    proxy = _make_proxy()
    perms = Permissions(
        allowed_servers=frozenset({"*"}),
        allowed_tools=None,
        max_tool_calls=10,
    )
    result = await proxy.handle_tool_call("gmail", "search", {}, perms, "t1")
    assert "error" not in result


async def test_tool_not_in_scope_is_denied():
    """Tool call to unlisted tool returns permission error."""
    proxy = _make_proxy()
    perms = Permissions(
        allowed_servers=frozenset({"gmail"}),
        allowed_tools=frozenset({"search"}),
        max_tool_calls=10,
    )
    result = await proxy.handle_tool_call("gmail", "send", {}, perms, "t1")
    assert "DENIED" in result["error"]
    assert "tool" in result["error"]


async def test_call_budget_enforced():
    """After max_tool_calls reached, all further calls denied."""
    proxy = _make_proxy()
    perms = Permissions(
        allowed_servers=frozenset({"*"}),
        allowed_tools=None,
        max_tool_calls=2,
    )
    # First two calls succeed
    r1 = await proxy.handle_tool_call("gmail", "search", {"q": "a"}, perms, "t1")
    assert "error" not in r1
    r2 = await proxy.handle_tool_call("gmail", "search", {"q": "b"}, perms, "t1")
    assert "error" not in r2
    # Third call denied
    r3 = await proxy.handle_tool_call("gmail", "search", {"q": "c"}, perms, "t1")
    assert "DENIED" in r3["error"]
    assert "budget" in r3["error"]


async def test_banned_operation_denied():
    """Banned server:tool combo always denied regardless of other permissions."""
    proxy = _make_proxy()
    perms = Permissions(
        allowed_servers=frozenset({"*"}),
        allowed_tools=None,
        max_tool_calls=100,
        banned_operations=frozenset({"gmail:delete_all"}),
    )
    result = await proxy.handle_tool_call("gmail", "delete_all", {}, perms, "t1")
    assert "DENIED" in result["error"]
    assert "banned" in result["error"]


async def test_idempotency_returns_cached():
    """Same (trigger_id, server, tool, args) returns cached result."""
    mock = MockMCPConnection({"emails": ["msg1"]})
    proxy = _make_proxy({"gmail": mock})
    perms = Permissions(
        allowed_servers=frozenset({"*"}),
        allowed_tools=None,
        max_tool_calls=10,
    )
    args = {"q": "test"}
    r1 = await proxy.handle_tool_call("gmail", "search", args, perms, "t1")
    r2 = await proxy.handle_tool_call("gmail", "search", args, perms, "t1")
    assert r1 == r2
    # MCP server called only once
    assert len(mock.calls) == 1


async def test_idempotency_different_trigger_not_cached():
    """Different trigger_id does NOT return cached result from another trigger."""
    mock = MockMCPConnection({"emails": ["msg1"]})
    proxy = _make_proxy({"gmail": mock})
    perms = Permissions(
        allowed_servers=frozenset({"*"}),
        allowed_tools=None,
        max_tool_calls=10,
    )
    args = {"q": "test"}
    await proxy.handle_tool_call("gmail", "search", args, perms, "t1")
    await proxy.handle_tool_call("gmail", "search", args, perms, "t2")
    # MCP server called twice (different triggers)
    assert len(mock.calls) == 2


# --- Additional safety tests ---


def test_permissions_frozen():
    """Permissions dataclass is immutable."""
    p = Permissions(
        allowed_servers=frozenset({"gmail"}),
        allowed_tools=None,
        max_tool_calls=10,
    )
    with pytest.raises(AttributeError):
        p.max_tool_calls = 99


def test_permissions_defaults():
    p = Permissions(
        allowed_servers=frozenset({"*"}),
        allowed_tools=None,
        max_tool_calls=30,
    )
    assert p.banned_operations == frozenset()
