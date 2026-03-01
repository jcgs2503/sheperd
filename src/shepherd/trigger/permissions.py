from dataclasses import dataclass, field
from time import time


@dataclass(frozen=True)
class Permissions:
    """Immutable permission scope for a single trigger."""

    allowed_servers: frozenset[str]
    allowed_tools: frozenset[str] | None
    max_tool_calls: int
    banned_operations: frozenset[str] = frozenset()


@dataclass
class TriggerEvent:
    """A single unit of work. Stateless — no reference to prior triggers."""

    trigger_id: str
    source: str
    payload: dict
    permissions: Permissions
    timestamp: float = field(default_factory=time)
