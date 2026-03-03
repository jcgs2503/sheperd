# CLAUDE.md — Shepherd Phase 1: Safe Execution Runtime

## What You're Building

The foundation layer of Shepherd: a single-agent runtime that executes tool calls safely via Anthropic's Programmatic Tool Calling (PTC), with hard permission limits enforced by the runtime (not the model). This is Phase 1 of a larger multi-agent system — see VISION.md for the full plan.

By the end of this phase: a user types a command in a CLI REPL → the runtime builds a PTC request → Claude writes code that calls tools → the runtime validates every tool call against permissions before routing to MCP servers → response is printed. The agent cannot exceed its permissions regardless of what it generates.

## Architecture

```
CLI REPL
  │
  ▼
Trigger (structures command + attaches Permissions)
  │
  ▼
Agent Runner (builds API request, runs PTC loop)
  │
  ▼ (on each tool_use from sandbox)
Toolkit Proxy
  ├── Tier 1 check: server allowed? tool allowed? budget exceeded?
  ├── Idempotency check: seen this exact call before?
  ├── Credential injection from vault
  └── Route to MCP server → return result to sandbox
  │
  ▼ (on final response)
Print response + append to audit log
```

All in one process. No microservices, no HTTP between components, no signing.

## Core Principle: The Agent is Untrusted

The agent (Claude + PTC sandbox) is treated as untrusted compute. It generates tool calls, but NEVER executes them directly. Every tool call passes through the toolkit proxy which enforces permissions. The agent can't:

- Call a server not in its allowed list
- Exceed its call budget
- Bypass Tier 1 limits
- Access credentials (injected by the proxy, never exposed to the agent)

This works because PTC tool calls pause the sandbox and return to YOUR daemon. You validate, then resume. The agent only sees tool results, never the enforcement logic.

## Data Structures

```python
from dataclasses import dataclass, field
from time import time


@dataclass(frozen=True)
class Permissions:
    """Immutable permission scope for a single trigger."""
    allowed_servers: frozenset[str]         # {"gmail", "calendar"} or {"*"} for all
    allowed_tools: frozenset[str] | None    # None = all tools on allowed servers
    max_tool_calls: int                     # hard budget, runtime kills after this
    banned_operations: frozenset[str] = frozenset()  # "gmail:delete_all", "calendar:drop"


@dataclass
class TriggerEvent:
    """A single unit of work. Stateless — no reference to prior triggers."""
    trigger_id: str
    source: str               # "cli", "cron:morning-brief", "telegram:123456"
    payload: dict             # {"user_input": "check my email"}
    permissions: Permissions
    timestamp: float = field(default_factory=time)
```

## Module Specifications

### `src/shepherd/config.py`

Load and validate `shepherd.toml`. Use `tomllib` (stdlib 3.11+). Return typed dataclasses, not dicts.

```toml
# ~/.shepherd/config/shepherd.toml

[model]
provider = "anthropic"
model = "claude-sonnet-4-5-20250929"
api_key_env = "ANTHROPIC_API_KEY"       # env var name, NOT the key itself

[memory]
db_path = "~/.shepherd/data/facts.sqlite"

[audit]
dir = "~/.shepherd/audit"

[[mcp.servers]]
name = "gmail"
command = "npx"
args = ["-y", "@anthropic/mcp-gmail"]
env = { GOOGLE_CREDS = "$GOOGLE_CREDS_PATH" }    # $ prefix = resolve from env

[[mcp.servers]]
name = "calendar"
command = "npx"
args = ["-y", "@anthropic/mcp-gcal"]

[[mcp.servers]]
name = "filesystem"
command = "npx"
args = ["-y", "@anthropic/mcp-filesystem", "/home/user/documents"]

# Trigger configs (used in Phase 1 only for the CLI trigger)
[[triggers]]
id = "cli-repl"
type = "cli"
allowed_servers = ["*"]
max_tool_calls = 30
banned_operations = ["gmail:delete_all"]
```

### `src/shepherd/memory/kv.py`

SQLite + FTS5. Async via `aiosqlite`. Four operations exposed as tool handlers.

```python
class FactStore:
    """Flat KV with full-text search. ~100-500 personal facts."""

    async def init_db(self) -> None: ...
    async def get(self, key: str) -> str | None: ...
    async def set(self, key: str, value: str) -> None: ...
    async def delete(self, key: str) -> bool: ...
    async def list_keys(self, prefix: str) -> list[str]: ...
    async def search(self, query: str, limit: int = 10) -> list[tuple[str, str]]: ...
```

Schema:
```sql
CREATE TABLE IF NOT EXISTS facts (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(
    key, value, content=facts, content_rowid=rowid
);
-- Triggers to keep FTS in sync
CREATE TRIGGER IF NOT EXISTS facts_ai AFTER INSERT ON facts BEGIN
    INSERT INTO facts_fts(rowid, key, value) VALUES (new.rowid, new.key, new.value);
END;
CREATE TRIGGER IF NOT EXISTS facts_ad AFTER DELETE ON facts BEGIN
    INSERT INTO facts_fts(facts_fts, rowid, key, value) VALUES('delete', old.rowid, old.key, old.value);
END;
CREATE TRIGGER IF NOT EXISTS facts_au AFTER UPDATE ON facts BEGIN
    INSERT INTO facts_fts(facts_fts, rowid, key, value) VALUES('delete', old.rowid, old.key, old.value);
    INSERT INTO facts_fts(rowid, key, value) VALUES (new.rowid, new.key, new.value);
END;
```

### `src/shepherd/toolkit/proxy.py`

The safety enforcement layer. Every tool call from the agent passes through here.

```python
class ToolkitProxy:
    """Validates permissions and routes tool calls to MCP servers."""

    async def handle_tool_call(
        self, server: str, tool: str, args: dict,
        permissions: Permissions, trigger_id: str,
    ) -> dict:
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
        dedup_key = self._make_dedup_key(trigger_id, server, tool, args)
        cached = self._idempotency_cache.get(dedup_key)
        if cached is not None:
            return cached

        # 6. Route to MCP server
        result = await self._connections[server].call_tool(tool, args)

        # 7. Cache result for idempotency
        self._idempotency_cache[dedup_key] = result
        return result
```

### `src/shepherd/toolkit/connection.py`

MCP server lifecycle management. Spawn stdio-based MCP servers as child processes, maintain connections, handle reconnection.

```python
class MCPConnectionManager:
    """Manages MCP server processes and connections."""

    async def start_server(self, name: str, command: str, args: list[str], env: dict | None) -> None: ...
    async def call_tool(self, server: str, tool: str, arguments: dict) -> dict: ...
    async def list_tools(self, server: str) -> list[dict]: ...
    async def shutdown(self) -> None: ...
```

Use the `mcp` SDK's `StdioServerParameters` and `stdio_client` for spawning. Each server is a child process communicating via stdio JSON-RPC.

### `src/shepherd/toolkit/index.py`

BM25 tool discovery index. When the agent calls `discover_tools("send email")`, this returns matching tool schemas from all connected MCP servers.

```python
class ToolIndex:
    """FTS5-backed tool schema search."""

    async def index_server(self, server_name: str, tools: list[dict]) -> None:
        """Index all tools from an MCP server."""

    async def search(self, query: str, limit: int = 5) -> list[dict]:
        """BM25 search over tool names and descriptions."""
```

Separate SQLite database (`~/.shepherd/data/tools.sqlite`). Re-indexed on daemon start when MCP servers connect.

### `src/shepherd/toolkit/idempotency.py`

Simple in-memory cache keyed by `(trigger_id, server, tool, hash(args))`. TTL = lifetime of the trigger (cleared after trigger completes). Prevents duplicate side effects if PTC retries a tool call.

### `src/shepherd/agent/client.py`

Thin wrapper around `anthropic.AsyncAnthropic`. Handles PTC-specific request building.

```python
class AgentClient:
    """Anthropic API client configured for PTC."""

    async def run_trigger(
        self, system: str, user_message: str, tools: list[dict],
    ) -> AsyncGenerator[ToolCall | FinalResponse, None]:
        """
        Send PTC request, yield tool calls as they come.
        Caller handles each tool call and sends results back.
        Yields FinalResponse when the agent is done.
        """
```

PTC request structure:
```python
response = await self.client.messages.create(
    model=self.model,
    max_tokens=4096,
    system=system,
    messages=[{"role": "user", "content": user_message}],
    tools=tools,
    betas=["interleaved-thinking-2025-05-14"],
)
```

The tool loop: when `response.stop_reason == "tool_use"`, extract tool calls, yield them to caller, collect results, send back as `tool_result` messages, get next response. Repeat until `stop_reason == "end_turn"`.

### `src/shepherd/agent/runner.py`

Orchestrates a single trigger execution end-to-end.

```python
async def run_trigger(
    event: TriggerEvent,
    client: AgentClient,
    toolkit: ToolkitProxy,
    facts: FactStore,
    tool_index: ToolIndex,
    audit: AuditLog,
) -> str:
    """Execute a single trigger. Returns the agent's final response text."""

    # 1. Build system prompt (static mission, <500 tokens)
    system = MISSION_PROMPT

    # 2. Build user message from trigger event
    user_message = format_trigger_event(event)

    # 3. Build tool list
    tools = build_tool_list()  # code_execution + execute_tool + fact tools + discover_tools

    # 4. Run PTC loop
    async for item in client.run_trigger(system, user_message, tools):
        if isinstance(item, ToolCall):
            # Route through appropriate handler
            match item.name:
                case "execute_tool":
                    result = await toolkit.handle_tool_call(
                        item.input["server"], item.input["tool"], item.input["args"],
                        event.permissions, event.trigger_id,
                    )
                case "save_fact":
                    await facts.set(item.input["key"], item.input["value"])
                    result = {"status": "saved"}
                case "get_fact":
                    value = await facts.get(item.input["key"])
                    result = {"value": value} if value else {"error": "not found"}
                case "list_facts":
                    keys = await facts.list_keys(item.input["prefix"])
                    result = {"keys": keys}
                case "search_facts":
                    matches = await facts.search(item.input["query"])
                    result = {"results": [{"key": k, "value": v} for k, v in matches]}
                case "discover_tools":
                    matches = await tool_index.search(item.input["query"])
                    result = {"tools": matches}
                case _:
                    result = {"error": f"unknown tool: {item.name}"}

            # Send result back to PTC sandbox
            item.send_result(result)

        elif isinstance(item, FinalResponse):
            # 5. Audit log
            await audit.append(event, item.text)
            return item.text
```

### `src/shepherd/audit/log.py`

Append-only JSONL. One file per day. Each entry: trigger event + agent response + tool calls made + permissions used.

```python
class AuditLog:
    async def append(self, event: TriggerEvent, response: str, tool_calls: list[dict] | None = None) -> None:
        """Append a trigger execution record to today's log."""
```

Format:
```json
{"timestamp": 1709312400, "trigger_id": "abc123", "source": "cli", "permissions": {"allowed_servers": ["*"], "max_tool_calls": 30}, "tool_calls": [{"server": "gmail", "tool": "search", "result": "ok"}], "response": "You have 3 unread emails..."}
```

### `src/shepherd/cli.py`

Click-based CLI. Phase 1 commands:

```bash
shepherd chat                # interactive REPL (main entry point for Phase 1)
shepherd facts list [prefix] # list stored facts
shepherd facts set <k> <v>   # manually set a fact
shepherd facts search <q>    # FTS search
shepherd config validate     # check shepherd.toml
```

The `chat` command:
1. Load config
2. Initialize FactStore, ToolIndex, AuditLog
3. Start MCP server connections
4. Index available tools
5. Enter REPL loop: read input → create TriggerEvent with CLI permissions → run_trigger → print response

### Mission Prompt

```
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
```

## Project Setup

```
shepherd/
├── pyproject.toml
├── CLAUDE.md                  # this file
├── VISION.md                  # full multi-phase plan
├── src/shepherd/
│   ├── __init__.py
│   ├── cli.py
│   ├── config.py
│   ├── trigger/
│   │   ├── __init__.py
│   │   ├── permissions.py     # Permissions, TriggerEvent dataclasses
│   │   └── sources/
│   │       ├── __init__.py
│   │       └── cli_repl.py    # interactive REPL
│   ├── toolkit/
│   │   ├── __init__.py
│   │   ├── proxy.py           # permission enforcement + routing
│   │   ├── connection.py      # MCP server lifecycle
│   │   ├── index.py           # BM25 tool discovery
│   │   └── idempotency.py     # dedup cache
│   ├── memory/
│   │   ├── __init__.py
│   │   └── kv.py              # SQLite + FTS5 fact store
│   ├── agent/
│   │   ├── __init__.py
│   │   ├── client.py          # Anthropic API wrapper
│   │   └── runner.py          # trigger execution orchestrator
│   └── audit/
│       ├── __init__.py
│       └── log.py             # JSONL audit trail
└── tests/
    ├── test_permissions.py    # Tier 1 enforcement (CRITICAL — must be thorough)
    ├── test_kv.py             # fact store CRUD + FTS5
    ├── test_idempotency.py    # dedup behavior
    └── test_runner.py         # end-to-end with mocked API + MCP
```

### pyproject.toml

```toml
[project]
name = "shepherd"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = [
    "anthropic>=0.52.0",
    "mcp>=1.0.0",
    "aiosqlite>=0.21.0",
    "click>=8.1.0",
    "pyrage>=1.2.0",
]

[project.optional-dependencies]
dev = ["pytest>=8.0", "pytest-asyncio>=0.25.0", "ruff>=0.9.0", "black>=24.0"]

[project.scripts]
shepherd = "shepherd.cli:main"

[tool.black]
line-length = 100

[tool.ruff]
line-length = 100

[tool.pytest.ini_options]
asyncio_mode = "auto"
```

## Code Rules

- Python 3.12+. Use `X | Y` unions, `match`, `dataclasses`, `tomllib`.
- `async` for all I/O. `asyncio` everywhere.
- Dataclasses for data, not dicts. Type annotations on everything.
- No classes where functions work. No inheritance where composition works.
- Modules <300 lines.
- `logging` only, no `print` (except CLI output).
- Fail loud — no bare `except:`, no silent swallows.
- `uv run black --line-length 100 .` and `uv run ruff check .` must pass.

## Build Order Within Phase 1

Build in this order. Each step produces something testable.

**Step 1**: `config.py` + `trigger/permissions.py`
Load TOML, produce typed config dataclasses. Permissions and TriggerEvent structs.
Test: config loads, validates, rejects bad input.

**Step 2**: `memory/kv.py`
FactStore with SQLite + FTS5. All CRUD + search.
Test: set/get/delete/list/search all work. FTS returns ranked results.

**Step 3**: `toolkit/idempotency.py` + `toolkit/proxy.py` (permission logic only, no MCP yet)
ToolkitProxy with permission checks. Mock the MCP call, test that denied calls return errors.
Test: server not allowed → denied. Budget exceeded → denied. Banned op → denied. Allowed → passes through.

**Step 4**: `toolkit/connection.py` + `toolkit/index.py`
MCP server spawning and tool indexing. Connect to at least one real MCP server (filesystem is easiest to test).
Test: server starts, tools listed, index searchable.

**Step 5**: `agent/client.py` + `agent/runner.py`
Anthropic API wrapper with PTC loop. Runner that wires everything together.
Test: mock API returns tool_use → runner routes to toolkit → mock result returned → final response.

**Step 6**: `cli.py` + `trigger/sources/cli_repl.py` + `audit/log.py`
CLI REPL that ties it all together. Audit logging.
Test: end-to-end — type command, get response, check audit log.

## Tests That Must Pass Before Phase 1 Is Done

```python
# test_permissions.py — these are the CRITICAL safety tests

def test_server_not_in_scope_is_denied():
    """Tool call to unlisted server returns permission error."""

def test_wildcard_allows_all_servers():
    """Permissions with {"*"} allow any server."""

def test_tool_not_in_scope_is_denied():
    """Tool call to unlisted tool returns permission error."""

def test_call_budget_enforced():
    """After max_tool_calls reached, all further calls denied."""

def test_banned_operation_denied():
    """Banned server:tool combo always denied regardless of other permissions."""

def test_idempotency_returns_cached():
    """Same (trigger_id, server, tool, args) returns cached result."""

def test_idempotency_different_trigger_not_cached():
    """Different trigger_id does NOT return cached result from another trigger."""
```

## What This Phase Does NOT Include

- Telegram integration (Phase 2)
- Compliance agent / Tier 2 review (Phase 2)
- Inter-agent messaging (Phase 2)
- Multiple agent roles (Phase 3)
- Proactive triggers / scheduling (Phase 4)
- Vault / credential encryption (Phase 2 — Phase 1 uses env vars directly)

Keep scope tight. Phase 1 is: one agent, safe tool calls, CLI interface.

## State Paths

```
~/.shepherd/
├── config/shepherd.toml
├── data/
│   ├── facts.sqlite       # personal facts KV
│   └── tools.sqlite       # BM25 tool index
├── audit/
│   └── YYYY-MM-DD.jsonl   # daily audit logs
└── logs/
    └── shepherd.log
```
