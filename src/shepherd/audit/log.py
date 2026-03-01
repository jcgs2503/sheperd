import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from time import time

from shepherd.trigger.permissions import TriggerEvent

log = logging.getLogger(__name__)


class AuditLog:
    """Append-only JSONL audit trail. One file per day."""

    def __init__(self, audit_dir: str | Path) -> None:
        self._dir = Path(audit_dir)
        self._dir.mkdir(parents=True, exist_ok=True)

    def _today_path(self) -> Path:
        date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        return self._dir / f"{date_str}.jsonl"

    async def append(
        self,
        event: TriggerEvent,
        response: str,
        tool_calls: list[dict] | None = None,
    ) -> None:
        """Append a trigger execution record to today's log."""
        record = {
            "timestamp": time(),
            "trigger_id": event.trigger_id,
            "source": event.source,
            "permissions": {
                "allowed_servers": sorted(event.permissions.allowed_servers),
                "max_tool_calls": event.permissions.max_tool_calls,
            },
            "tool_calls": tool_calls or [],
            "response": response,
        }
        path = self._today_path()
        with open(path, "a") as f:
            f.write(json.dumps(record) + "\n")
