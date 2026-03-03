import os
import tempfile
from pathlib import Path

import pytest

from shepherd.config import load_config

VALID_TOML = """\
[model]
provider = "anthropic"
model = "claude-sonnet-4-5-20250929"
api_key_env = "ANTHROPIC_API_KEY"

[memory]
db_path = "~/.shepherd/data/facts.sqlite"

[audit]
dir = "~/.shepherd/audit"

[[mcp.servers]]
name = "gmail"
command = "npx"
args = ["-y", "@anthropic/mcp-gmail"]

[[triggers]]
id = "cli-repl"
type = "cli"
allowed_servers = ["*"]
max_tool_calls = 30
banned_operations = ["gmail:delete_all"]
"""


def _write_config(content: str) -> Path:
    f = tempfile.NamedTemporaryFile(mode="w", suffix=".toml", delete=False)
    f.write(content)
    f.close()
    return Path(f.name)


def test_valid_config_loads():
    path = _write_config(VALID_TOML)
    try:
        cfg = load_config(path)
        assert cfg.model.provider == "anthropic"
        assert cfg.model.model == "claude-sonnet-4-5-20250929"
        assert cfg.memory.db_path == Path("~/.shepherd/data/facts.sqlite").expanduser()
        assert len(cfg.servers) == 1
        assert cfg.servers[0].name == "gmail"
        assert len(cfg.triggers) == 1
        assert cfg.triggers[0].banned_operations == ["gmail:delete_all"]
    finally:
        os.unlink(path)


def test_missing_model_rejected():
    toml = """\
[memory]
db_path = "/tmp/facts.sqlite"
[audit]
dir = "/tmp/audit"
"""
    path = _write_config(toml)
    try:
        with pytest.raises(ValueError, match="Missing.*model"):
            load_config(path)
    finally:
        os.unlink(path)


def test_missing_required_model_field():
    toml = """\
[model]
provider = "anthropic"
# missing model and api_key_env
[memory]
db_path = "/tmp/facts.sqlite"
[audit]
dir = "/tmp/audit"
"""
    path = _write_config(toml)
    try:
        with pytest.raises(ValueError, match="Missing required field"):
            load_config(path)
    finally:
        os.unlink(path)


def test_bad_toml_rejected():
    path = _write_config("this is not valid [[[toml")
    try:
        with pytest.raises(Exception):
            load_config(path)
    finally:
        os.unlink(path)


def test_file_not_found():
    with pytest.raises(FileNotFoundError):
        load_config("/nonexistent/path/shepherd.toml")


def test_env_var_resolution():
    toml = """\
[model]
provider = "anthropic"
model = "claude-sonnet-4-5-20250929"
api_key_env = "ANTHROPIC_API_KEY"

[memory]
db_path = "/tmp/facts.sqlite"

[audit]
dir = "/tmp/audit"

[[mcp.servers]]
name = "gmail"
command = "npx"
args = ["-y", "@anthropic/mcp-gmail"]
env = { GOOGLE_CREDS = "$TEST_CRED_PATH" }
"""
    os.environ["TEST_CRED_PATH"] = "/path/to/creds"
    path = _write_config(toml)
    try:
        cfg = load_config(path)
        assert cfg.servers[0].env["GOOGLE_CREDS"] == "/path/to/creds"
    finally:
        os.unlink(path)
        del os.environ["TEST_CRED_PATH"]
