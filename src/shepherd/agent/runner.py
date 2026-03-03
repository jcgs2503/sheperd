import logging

from shepherd.agent.client import AgentClient, FinalResponse, ToolCall
from shepherd.audit.log import AuditLog
from shepherd.memory.kv import FactStore
from shepherd.toolkit.index import ToolIndex
from shepherd.toolkit.proxy import ToolkitProxy
from shepherd.trigger.permissions import TriggerEvent

log = logging.getLogger(__name__)

MISSION_PROMPT = """\
You are Shepherd, a personal automation agent.

You handle tasks by writing Python code that calls tools via execute_tool().
Process results in code — only output a concise summary to the user.
Persist useful information via save_fact() for future reference.

Available tools:
- execute_tool(server, tool, args): Call an MCP server tool
- discover_tools(query): Search available tools by description
- save_fact(key, value): Store a fact (key format: "category:id", e.g. "preference:cuisine")
- get_fact(key): Retrieve a fact by exact key
- list_facts(prefix): List fact keys matching a prefix
- search_facts(query): Full-text search over facts

Rules:
1. Use discover_tools() first if you're unsure what tools exist.
2. Use get_fact()/search_facts() to check for known preferences before making decisions.
3. Never guess — if you need information, fetch it.
4. Be concise. Output actionable summaries, not raw data.
"""


def build_tool_list() -> list[dict]:
    """Build the list of tools available to the agent."""
    return [
        {
            "name": "execute_tool",
            "description": "Call an MCP server tool. Use discover_tools() first to find available tools.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "server": {"type": "string", "description": "MCP server name"},
                    "tool": {"type": "string", "description": "Tool name on the server"},
                    "args": {
                        "type": "object",
                        "description": "Arguments to pass to the tool",
                    },
                },
                "required": ["server", "tool", "args"],
            },
        },
        {
            "name": "discover_tools",
            "description": "Search available tools by description. Returns matching tool schemas.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query for tool discovery",
                    },
                },
                "required": ["query"],
            },
        },
        {
            "name": "save_fact",
            "description": "Store a fact for future reference. Key format: 'category:id'.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "key": {
                        "type": "string",
                        "description": "Fact key (e.g. 'preference:cuisine')",
                    },
                    "value": {"type": "string", "description": "Fact value"},
                },
                "required": ["key", "value"],
            },
        },
        {
            "name": "get_fact",
            "description": "Retrieve a fact by exact key.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "Fact key to retrieve"},
                },
                "required": ["key"],
            },
        },
        {
            "name": "list_facts",
            "description": "List fact keys matching a prefix.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "prefix": {
                        "type": "string",
                        "description": "Key prefix to filter by",
                        "default": "",
                    },
                },
                "required": ["prefix"],
            },
        },
        {
            "name": "search_facts",
            "description": "Full-text search over stored facts.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query"},
                },
                "required": ["query"],
            },
        },
    ]


def format_trigger_event(event: TriggerEvent) -> str:
    """Format a trigger event into a user message for the agent."""
    user_input = event.payload.get("user_input", "")
    return f"[Source: {event.source}] {user_input}"


async def run_trigger(
    event: TriggerEvent,
    client: AgentClient,
    toolkit: ToolkitProxy,
    facts: FactStore,
    tool_index: ToolIndex,
    audit: AuditLog,
) -> str:
    """Execute a single trigger. Returns the agent's final response text."""
    system = MISSION_PROMPT
    user_message = format_trigger_event(event)
    tools = build_tool_list()
    tool_calls_log: list[dict] = []

    async for item in client.run_trigger(system, user_message, tools):
        if isinstance(item, ToolCall):
            match item.name:
                case "execute_tool":
                    result = await toolkit.handle_tool_call(
                        item.input["server"],
                        item.input["tool"],
                        item.input.get("args", {}),
                        event.permissions,
                        event.trigger_id,
                    )
                case "save_fact":
                    await facts.set(item.input["key"], item.input["value"])
                    result = {"status": "saved"}
                case "get_fact":
                    value = await facts.get(item.input["key"])
                    result = {"value": value} if value else {"error": "not found"}
                case "list_facts":
                    keys = await facts.list_keys(item.input.get("prefix", ""))
                    result = {"keys": keys}
                case "search_facts":
                    matches = await facts.search(item.input["query"])
                    result = {"results": [{"key": k, "value": v} for k, v in matches]}
                case "discover_tools":
                    matches = await tool_index.search(item.input["query"])
                    result = {"tools": matches}
                case _:
                    result = {"error": f"unknown tool: {item.name}"}

            tool_calls_log.append({"tool": item.name, "input": item.input, "result": result})
            item.send_result(result)

        elif isinstance(item, FinalResponse):
            await audit.append(event, item.text, tool_calls=tool_calls_log)
            toolkit.clear_trigger(event.trigger_id)
            return item.text

    return "[No response from agent]"
