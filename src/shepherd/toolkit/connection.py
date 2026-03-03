import logging
from contextlib import AsyncExitStack
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

log = logging.getLogger(__name__)


class MCPServerConnection:
    """A single MCP server connection."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._session: ClientSession | None = None
        self._exit_stack: AsyncExitStack | None = None

    async def start(self, command: str, args: list[str], env: dict[str, str] | None = None) -> None:
        server_params = StdioServerParameters(command=command, args=args, env=env)
        self._exit_stack = AsyncExitStack()
        stdio_transport = await self._exit_stack.enter_async_context(stdio_client(server_params))
        read_stream, write_stream = stdio_transport
        self._session = await self._exit_stack.enter_async_context(
            ClientSession(read_stream, write_stream)
        )
        await self._session.initialize()
        log.info("MCP server '%s' started", self.name)

    async def call_tool(self, tool: str, arguments: dict) -> dict[str, Any]:
        if self._session is None:
            raise RuntimeError(f"Server '{self.name}' not connected")
        result = await self._session.call_tool(tool, arguments)
        # Convert MCP result to dict
        contents = []
        for item in result.content:
            if hasattr(item, "text"):
                contents.append({"type": "text", "text": item.text})
            else:
                contents.append({"type": str(type(item).__name__), "data": str(item)})
        return {"content": contents, "isError": result.isError}

    async def list_tools(self) -> list[dict]:
        if self._session is None:
            raise RuntimeError(f"Server '{self.name}' not connected")
        result = await self._session.list_tools()
        tools = []
        for tool in result.tools:
            tools.append(
                {
                    "name": tool.name,
                    "description": tool.description or "",
                    "inputSchema": tool.inputSchema,
                }
            )
        return tools

    async def stop(self) -> None:
        if self._exit_stack:
            await self._exit_stack.aclose()
            self._session = None
            self._exit_stack = None
            log.info("MCP server '%s' stopped", self.name)


class MCPConnectionManager:
    """Manages MCP server processes and connections."""

    def __init__(self) -> None:
        self._servers: dict[str, MCPServerConnection] = {}

    async def start_server(
        self, name: str, command: str, args: list[str], env: dict[str, str] | None = None
    ) -> None:
        conn = MCPServerConnection(name)
        await conn.start(command, args, env)
        self._servers[name] = conn

    def get_connection(self, server: str) -> MCPServerConnection:
        if server not in self._servers:
            raise KeyError(f"Server '{server}' not found")
        return self._servers[server]

    async def call_tool(self, server: str, tool: str, arguments: dict) -> dict:
        return await self.get_connection(server).call_tool(tool, arguments)

    async def list_tools(self, server: str) -> list[dict]:
        return await self.get_connection(server).list_tools()

    @property
    def server_names(self) -> list[str]:
        return list(self._servers.keys())

    async def shutdown(self) -> None:
        for name, conn in self._servers.items():
            try:
                await conn.stop()
            except Exception:
                log.exception("Error stopping server '%s'", name)
        self._servers.clear()
