import asyncio
import logging
import os
import sys
from pathlib import Path

import click

from shepherd.config import ShepherdConfig, load_config

log = logging.getLogger(__name__)

DEFAULT_CONFIG_PATH = Path("~/.shepherd/config/shepherd.toml").expanduser()


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )


def _load_cfg(config_path: str | None) -> ShepherdConfig:
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    return load_config(path)


@click.group()
def main() -> None:
    """Shepherd — personal automation agent."""
    _setup_logging()


@main.command()
@click.option("--config", "config_path", default=None, help="Path to shepherd.toml")
def chat(config_path: str | None) -> None:
    """Interactive REPL (main entry point for Phase 1)."""
    asyncio.run(_chat_async(config_path))


async def _chat_async(config_path: str | None) -> None:
    from shepherd.agent.client import AgentClient
    from shepherd.audit.log import AuditLog
    from shepherd.memory.kv import FactStore
    from shepherd.toolkit.connection import MCPConnectionManager
    from shepherd.toolkit.index import ToolIndex
    from shepherd.toolkit.proxy import ToolkitProxy
    from shepherd.trigger.permissions import Permissions
    from shepherd.trigger.sources.cli_repl import repl_loop

    cfg = _load_cfg(config_path)

    # Resolve API key
    api_key = os.environ.get(cfg.model.api_key_env, "")
    if not api_key:
        click.echo(f"Error: Set {cfg.model.api_key_env} environment variable.", err=True)
        sys.exit(1)

    # Initialize components
    facts = FactStore(cfg.memory.db_path)
    await facts.init_db()

    tool_index = ToolIndex(cfg.memory.db_path.parent / "tools.sqlite")
    await tool_index.init_db()

    audit = AuditLog(cfg.audit.dir)

    # Start MCP servers
    conn_manager = MCPConnectionManager()
    for srv in cfg.servers:
        try:
            await conn_manager.start_server(srv.name, srv.command, srv.args, srv.env)
            # Index tools from this server
            tools = await conn_manager.list_tools(srv.name)
            await tool_index.index_server(srv.name, tools)
            click.echo(f"Connected to MCP server '{srv.name}' ({len(tools)} tools)")
        except Exception:
            log.exception("Failed to start MCP server '%s'", srv.name)
            click.echo(f"Warning: Failed to start MCP server '{srv.name}'", err=True)

    # Build toolkit proxy with connections
    connections = {name: conn_manager.get_connection(name) for name in conn_manager.server_names}
    toolkit = ToolkitProxy(connections)

    # Build permissions from first CLI trigger config (or defaults)
    cli_trigger = next((t for t in cfg.triggers if t.type == "cli"), None)
    if cli_trigger:
        permissions = Permissions(
            allowed_servers=frozenset(cli_trigger.allowed_servers),
            allowed_tools=None,
            max_tool_calls=cli_trigger.max_tool_calls,
            banned_operations=frozenset(cli_trigger.banned_operations),
        )
    else:
        permissions = Permissions(
            allowed_servers=frozenset({"*"}),
            allowed_tools=None,
            max_tool_calls=30,
        )

    client = AgentClient(api_key=api_key, model=cfg.model.model)

    try:
        await repl_loop(client, toolkit, facts, tool_index, audit, permissions)
    finally:
        await conn_manager.shutdown()
        await facts.close()
        await tool_index.close()


@main.group()
def facts() -> None:
    """Manage stored facts."""


@facts.command("list")
@click.argument("prefix", default="")
@click.option("--config", "config_path", default=None, help="Path to shepherd.toml")
def facts_list(prefix: str, config_path: str | None) -> None:
    """List stored fact keys."""
    asyncio.run(_facts_list_async(prefix, config_path))


async def _facts_list_async(prefix: str, config_path: str | None) -> None:
    from shepherd.memory.kv import FactStore

    cfg = _load_cfg(config_path)
    store = FactStore(cfg.memory.db_path)
    await store.init_db()
    try:
        keys = await store.list_keys(prefix)
        if keys:
            for k in keys:
                click.echo(k)
        else:
            click.echo("No facts found.")
    finally:
        await store.close()


@facts.command("set")
@click.argument("key")
@click.argument("value")
@click.option("--config", "config_path", default=None, help="Path to shepherd.toml")
def facts_set(key: str, value: str, config_path: str | None) -> None:
    """Set a fact."""
    asyncio.run(_facts_set_async(key, value, config_path))


async def _facts_set_async(key: str, value: str, config_path: str | None) -> None:
    from shepherd.memory.kv import FactStore

    cfg = _load_cfg(config_path)
    store = FactStore(cfg.memory.db_path)
    await store.init_db()
    try:
        await store.set(key, value)
        click.echo(f"Saved: {key} = {value}")
    finally:
        await store.close()


@facts.command("search")
@click.argument("query")
@click.option("--config", "config_path", default=None, help="Path to shepherd.toml")
def facts_search(query: str, config_path: str | None) -> None:
    """Search facts."""
    asyncio.run(_facts_search_async(query, config_path))


async def _facts_search_async(query: str, config_path: str | None) -> None:
    from shepherd.memory.kv import FactStore

    cfg = _load_cfg(config_path)
    store = FactStore(cfg.memory.db_path)
    await store.init_db()
    try:
        results = await store.search(query)
        if results:
            for key, value in results:
                click.echo(f"{key}: {value}")
        else:
            click.echo("No results found.")
    finally:
        await store.close()


@main.command("config")
@click.argument("action", type=click.Choice(["validate"]))
@click.option("--config", "config_path", default=None, help="Path to shepherd.toml")
def config_cmd(action: str, config_path: str | None) -> None:
    """Config management commands."""
    if action == "validate":
        try:
            cfg = _load_cfg(config_path)
            click.echo("Config is valid.")
            click.echo(f"  Model: {cfg.model.model}")
            click.echo(f"  Servers: {', '.join(s.name for s in cfg.servers) or 'none'}")
            click.echo(f"  Triggers: {', '.join(t.id for t in cfg.triggers) or 'none'}")
        except Exception as e:
            click.echo(f"Config error: {e}", err=True)
            sys.exit(1)
