import logging
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ModelConfig:
    provider: str
    model: str
    api_key_env: str


@dataclass(frozen=True)
class MemoryConfig:
    db_path: Path


@dataclass(frozen=True)
class AuditConfig:
    dir: Path


@dataclass(frozen=True)
class MCPServerConfig:
    name: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] | None = None


@dataclass(frozen=True)
class TriggerConfig:
    id: str
    type: str
    allowed_servers: list[str]
    max_tool_calls: int
    banned_operations: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ShepherdConfig:
    model: ModelConfig
    memory: MemoryConfig
    audit: AuditConfig
    servers: list[MCPServerConfig]
    triggers: list[TriggerConfig]


def _resolve_path(raw: str) -> Path:
    """Resolve ~ in paths."""
    return Path(raw).expanduser()


def _resolve_env_vars(env: dict[str, str]) -> dict[str, str]:
    """Resolve $VAR references in env values from the environment."""
    resolved = {}
    for key, value in env.items():
        if isinstance(value, str) and value.startswith("$"):
            env_name = value[1:]
            env_value = os.environ.get(env_name, "")
            resolved[key] = env_value
        else:
            resolved[key] = value
    return resolved


def load_config(path: str | Path) -> ShepherdConfig:
    """Load and validate shepherd.toml, returning typed dataclasses."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")

    with open(path, "rb") as f:
        raw = tomllib.load(f)

    # Model config — required
    model_raw = raw.get("model")
    if not model_raw:
        raise ValueError("Missing [model] section in config")
    for field_name in ("provider", "model", "api_key_env"):
        if field_name not in model_raw:
            raise ValueError(f"Missing required field 'model.{field_name}'")
    model = ModelConfig(
        provider=model_raw["provider"],
        model=model_raw["model"],
        api_key_env=model_raw["api_key_env"],
    )

    # Memory config — required
    memory_raw = raw.get("memory")
    if not memory_raw or "db_path" not in memory_raw:
        raise ValueError("Missing [memory] section or memory.db_path")
    memory = MemoryConfig(db_path=_resolve_path(memory_raw["db_path"]))

    # Audit config — required
    audit_raw = raw.get("audit")
    if not audit_raw or "dir" not in audit_raw:
        raise ValueError("Missing [audit] section or audit.dir")
    audit = AuditConfig(dir=_resolve_path(audit_raw["dir"]))

    # MCP servers — optional
    servers = []
    mcp_raw = raw.get("mcp", {})
    for srv in mcp_raw.get("servers", []):
        if "name" not in srv or "command" not in srv:
            raise ValueError("Each MCP server must have 'name' and 'command'")
        env = None
        if "env" in srv:
            env = _resolve_env_vars(srv["env"])
        servers.append(
            MCPServerConfig(
                name=srv["name"],
                command=srv["command"],
                args=srv.get("args", []),
                env=env,
            )
        )

    # Triggers — optional
    triggers = []
    for trig in raw.get("triggers", []):
        if "id" not in trig or "type" not in trig:
            raise ValueError("Each trigger must have 'id' and 'type'")
        triggers.append(
            TriggerConfig(
                id=trig["id"],
                type=trig["type"],
                allowed_servers=trig.get("allowed_servers", []),
                max_tool_calls=trig.get("max_tool_calls", 30),
                banned_operations=trig.get("banned_operations", []),
            )
        )

    return ShepherdConfig(
        model=model,
        memory=memory,
        audit=audit,
        servers=servers,
        triggers=triggers,
    )
