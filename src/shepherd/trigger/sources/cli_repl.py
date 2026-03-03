import asyncio
import logging
import uuid

from shepherd.agent.client import AgentClient
from shepherd.agent.runner import run_trigger
from shepherd.audit.log import AuditLog
from shepherd.memory.kv import FactStore
from shepherd.toolkit.index import ToolIndex
from shepherd.toolkit.proxy import ToolkitProxy
from shepherd.trigger.permissions import Permissions, TriggerEvent

log = logging.getLogger(__name__)


async def repl_loop(
    client: AgentClient,
    toolkit: ToolkitProxy,
    facts: FactStore,
    tool_index: ToolIndex,
    audit: AuditLog,
    permissions: Permissions,
) -> None:
    """Interactive REPL loop. Each input creates a TriggerEvent and runs it."""
    print("Shepherd REPL — type 'exit' or 'quit' to stop.")
    print()

    while True:
        try:
            user_input = await asyncio.get_event_loop().run_in_executor(
                None, lambda: input("shepherd> ")
            )
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye.")
            break

        user_input = user_input.strip()
        if not user_input:
            continue
        if user_input.lower() in ("exit", "quit"):
            print("Goodbye.")
            break

        event = TriggerEvent(
            trigger_id=str(uuid.uuid4()),
            source="cli",
            payload={"user_input": user_input},
            permissions=permissions,
        )

        try:
            response = await run_trigger(event, client, toolkit, facts, tool_index, audit)
            print(f"\n{response}\n")
        except Exception:
            log.exception("Error processing trigger %s", event.trigger_id)
            print("\n[Error processing your request. Check logs for details.]\n")
