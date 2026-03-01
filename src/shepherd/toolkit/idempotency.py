import hashlib
import json
from typing import Any


class IdempotencyCache:
    """In-memory dedup cache keyed by (trigger_id, server, tool, hash(args)).

    TTL = lifetime of the trigger (cleared after trigger completes).
    Prevents duplicate side effects if PTC retries a tool call.
    """

    def __init__(self) -> None:
        self._cache: dict[str, Any] = {}

    @staticmethod
    def _make_key(trigger_id: str, server: str, tool: str, args: dict) -> str:
        args_hash = hashlib.sha256(json.dumps(args, sort_keys=True).encode()).hexdigest()[:16]
        return f"{trigger_id}:{server}:{tool}:{args_hash}"

    def get(self, trigger_id: str, server: str, tool: str, args: dict) -> Any | None:
        key = self._make_key(trigger_id, server, tool, args)
        return self._cache.get(key)

    def set(self, trigger_id: str, server: str, tool: str, args: dict, result: Any) -> None:
        key = self._make_key(trigger_id, server, tool, args)
        self._cache[key] = result

    def clear_trigger(self, trigger_id: str) -> None:
        """Remove all cached results for a given trigger."""
        to_remove = [k for k in self._cache if k.startswith(f"{trigger_id}:")]
        for k in to_remove:
            del self._cache[k]
