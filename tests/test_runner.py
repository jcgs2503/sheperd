"""End-to-end runner test with mocked Anthropic API + mocked MCP."""

import tempfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from shepherd.agent.client import AgentClient, FinalResponse, ToolCall
from shepherd.agent.runner import run_trigger
from shepherd.audit.log import AuditLog
from shepherd.memory.kv import FactStore
from shepherd.toolkit.index import ToolIndex
from shepherd.toolkit.proxy import ToolkitProxy
from shepherd.trigger.permissions import Permissions, TriggerEvent


class MockMCPConnection:
    def __init__(self, result: dict | None = None):
        self.result = result or {"content": [{"type": "text", "text": "ok"}], "isError": False}

    async def call_tool(self, tool: str, arguments: dict) -> dict:
        return self.result


def _make_event() -> TriggerEvent:
    return TriggerEvent(
        trigger_id="test-123",
        source="cli",
        payload={"user_input": "check my email"},
        permissions=Permissions(
            allowed_servers=frozenset({"*"}),
            allowed_tools=None,
            max_tool_calls=30,
        ),
    )


@pytest.fixture
async def fact_store():
    with tempfile.TemporaryDirectory() as tmp:
        store = FactStore(Path(tmp) / "facts.sqlite")
        await store.init_db()
        yield store
        await store.close()


@pytest.fixture
async def tool_index():
    with tempfile.TemporaryDirectory() as tmp:
        idx = ToolIndex(Path(tmp) / "tools.sqlite")
        await idx.init_db()
        yield idx
        await idx.close()


@pytest.fixture
def audit_log():
    with tempfile.TemporaryDirectory() as tmp:
        yield AuditLog(tmp)


async def test_runner_tool_routing(fact_store, tool_index, audit_log):
    """Test that runner routes tool calls correctly and returns final response."""
    mock_conn = MockMCPConnection(
        {"content": [{"type": "text", "text": "3 unread emails"}], "isError": False}
    )
    toolkit = ToolkitProxy({"gmail": mock_conn})
    event = _make_event()

    # Create a mock AgentClient that simulates a PTC loop:
    # 1. First yields a tool call to execute_tool
    # 2. Then yields a final response
    async def mock_run_trigger(system, user_message, tools):
        # First: agent calls execute_tool
        tc = ToolCall(
            id="tc1",
            name="execute_tool",
            input={"server": "gmail", "tool": "search", "args": {"q": "is:unread"}},
        )
        yield tc
        # tc._result is set by the runner after yielding

        # Second: agent returns final response
        yield FinalResponse(text="You have 3 unread emails.")

    client = MagicMock(spec=AgentClient)
    client.run_trigger = mock_run_trigger

    result = await run_trigger(event, client, toolkit, fact_store, tool_index, audit_log)
    assert result == "You have 3 unread emails."


async def test_runner_save_fact(fact_store, tool_index, audit_log):
    """Test that save_fact tool call stores data in FactStore."""
    toolkit = ToolkitProxy({})
    event = _make_event()

    async def mock_run_trigger(system, user_message, tools):
        tc = ToolCall(
            id="tc1", name="save_fact", input={"key": "preference:cuisine", "value": "Italian"}
        )
        yield tc
        yield FinalResponse(text="Saved your preference.")

    client = MagicMock(spec=AgentClient)
    client.run_trigger = mock_run_trigger

    result = await run_trigger(event, client, toolkit, fact_store, tool_index, audit_log)
    assert result == "Saved your preference."
    assert await fact_store.get("preference:cuisine") == "Italian"


async def test_runner_discover_tools(fact_store, tool_index, audit_log):
    """Test that discover_tools routes to the tool index."""
    await tool_index.index_server(
        "gmail",
        [
            {"name": "send_email", "description": "Send an email", "inputSchema": {}},
        ],
    )
    toolkit = ToolkitProxy({})
    event = _make_event()

    async def mock_run_trigger(system, user_message, tools):
        tc = ToolCall(id="tc1", name="discover_tools", input={"query": "send email"})
        yield tc
        yield FinalResponse(text="Found send_email tool.")

    client = MagicMock(spec=AgentClient)
    client.run_trigger = mock_run_trigger

    result = await run_trigger(event, client, toolkit, fact_store, tool_index, audit_log)
    assert result == "Found send_email tool."


async def test_runner_denied_tool_call(fact_store, tool_index, audit_log):
    """Test that denied tool calls return errors without crashing."""
    toolkit = ToolkitProxy({"gmail": MockMCPConnection()})
    event = TriggerEvent(
        trigger_id="test-deny",
        source="cli",
        payload={"user_input": "delete all"},
        permissions=Permissions(
            allowed_servers=frozenset({"*"}),
            allowed_tools=None,
            max_tool_calls=30,
            banned_operations=frozenset({"gmail:delete_all"}),
        ),
    )

    async def mock_run_trigger(system, user_message, tools):
        tc = ToolCall(
            id="tc1",
            name="execute_tool",
            input={"server": "gmail", "tool": "delete_all", "args": {}},
        )
        yield tc
        # Agent gets the denial and produces a response
        yield FinalResponse(text="I cannot delete all emails — operation is banned.")

    client = MagicMock(spec=AgentClient)
    client.run_trigger = mock_run_trigger

    result = await run_trigger(event, client, toolkit, fact_store, tool_index, audit_log)
    assert "banned" in result.lower() or "cannot" in result.lower()
