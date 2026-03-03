import logging
from typing import Any, Protocol

from shepherd.toolkit.idempotency import IdempotencyCache
from shepherd.trigger.permissions import Permissions

log = logging.getLogger(__name__)


class MCPConnection(Protocol):
    """Protocol for MCP server connection — call_tool method."""

    async def call_tool(self, tool: str, arguments: dict) -> dict: ...


class ToolkitProxy:
    """Validates permissions and routes tool calls to MCP servers."""

    def __init__(self, connections: dict[str, MCPConnection]) -> None:
        self._connections = connections
        self._idempotency = IdempotencyCache()
        self._call_counts: dict[str, int] = {}

    def _increment_call_count(self, trigger_id: str) -> int:
        self._call_counts[trigger_id] = self._call_counts.get(trigger_id, 0) + 1
        return self._call_counts[trigger_id]

    def clear_trigger(self, trigger_id: str) -> None:
        """Clean up state for a completed trigger."""
        self._idempotency.clear_trigger(trigger_id)
        self._call_counts.pop(trigger_id, None)

    async def handle_tool_call(
        self,
        server: str,
        tool: str,
        args: dict,
        permissions: Permissions,
        trigger_id: str,
    ) -> dict[str, Any]:
        # 1. Tier 1: Is this server allowed?
        if permissions.allowed_servers != frozenset({"*"}):
            if server not in permissions.allowed_servers:
                return {"error": f"DENIED: server '{server}' not in scope"}

        # 2. Tier 1: Is this tool allowed?
        if permissions.allowed_tools is not None:
            if tool not in permissions.allowed_tools:
                return {"error": f"DENIED: tool '{tool}' not allowed"}

        # 3. Tier 1: Is this operation banned?
        op = f"{server}:{tool}"
        if op in permissions.banned_operations:
            return {"error": f"DENIED: operation '{op}' is banned"}

        # 4. Tier 1: Call budget check
        count = self._increment_call_count(trigger_id)
        if count > permissions.max_tool_calls:
            return {"error": f"DENIED: call budget exceeded ({permissions.max_tool_calls})"}

        # 5. Idempotency check
        cached = self._idempotency.get(trigger_id, server, tool, args)
        if cached is not None:
            return cached

        # 6. Route to MCP server
        if server not in self._connections:
            return {"error": f"Server '{server}' not connected"}
        result = await self._connections[server].call_tool(tool, args)

        # 7. Cache result for idempotency
        self._idempotency.set(trigger_id, server, tool, args, result)
        return result
