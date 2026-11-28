"""Live check that the CLI still honours `CLAUDE_CODE_MCP_STARTUP_WAIT_MS` (#1095): run it at
every pin bump, since the variable is undocumented (DECISIONS, #1095's VERIFY row).

    ZAB_LIVE=claude uv run pytest -q -s tests/live/test_claude_mcp_wait_live.py
    ZAB_LIVE=claude ZAB_CLAUDE_BINARY=/path/to/claude-2.1.311 uv run pytest ...   # the pin

No Zulip: two one-word turns with the bridge's argv (steerable, so `--input-format
stream-json`, the mode in which the CLI doesn't wait for MCP servers by itself) and
`--no-session-persistence`. The scratch project under pytest's tmp_path has one project-scope
MCP server, `slow_mcp_server.py`, which takes `DELAY_S` to connect. With the bridge's turn
environment, `system/init` must list it connected; without the variable, still pending,
which shows that the variable, not the CLI's default, made the difference. The account is
`ZAB_CLAUDE_ACCOUNT`, by default `~/.claude` (the development machine's account for live
tests since Nov 14).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from zab.backends import claude as cb
from zab.core.types import SessionSettings

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.getenv("ZAB_LIVE") != "claude", reason="Claude opt-in required"),
]
ACCOUNT = os.path.expanduser(os.getenv("ZAB_CLAUDE_ACCOUNT", "~/.claude"))
BINARY = os.getenv("ZAB_CLAUDE_BINARY", "claude")
SERVER = Path(__file__).with_name("slow_mcp_server.py")
#: Long enough that a turn which doesn't wait has sent its first request before the server
#: answers, short against `MCP_STARTUP_WAIT_MS`.
DELAY_S = 4.0


def project(tmp_path: Path) -> str:
    """A scratch project whose one MCP server is the slow one, approved by its settings."""
    server = {"command": sys.executable, "args": ["-I", str(SERVER), str(DELAY_S)]}
    (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {"slow": server}}))
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text('{"enableAllProjectMcpServers": true}')
    return str(tmp_path)


async def one_turn(cwd: str, *, mcp_wait: bool) -> tuple[dict[str, Any], float]:
    """`system/init` of one turn, and the turn's wall time."""
    config = cb.ClaudeConfig(binary=BINARY, accounts={"test": ACCOUNT}, steer=True)
    settings = SessionSettings(model="haiku", approval="bypassPermissions")
    argv = cb.build_argv(config, settings, session_id=cb.new_session_id(), resume=False)
    argv.append("--no-session-persistence")
    prompt = "Reply with the single word OK."
    found: dict[str, Any] = {}

    def on_object(obj: dict[str, Any]) -> None:
        if obj.get("type") == "system" and obj.get("subtype") == "init":
            found.setdefault("init", obj)

    start = time.monotonic()
    code, stderr = await cb.run_turn(
        argv,
        env=cb.turn_env(ACCOUNT, mcp_wait=mcp_wait),
        cwd=cwd,
        prompt=prompt,
        on_object=on_object,
        stream_input=cb.StreamInput(prompt),
    )
    assert code == 0, stderr
    return found["init"], time.monotonic() - start


def status(init: dict[str, Any]) -> str | None:
    return next((s.get("status") for s in init.get("mcp_servers", []) if s["name"] == "slow"), None)


async def test_the_turn_waits_for_a_slow_mcp_server_only_with_the_variable(tmp_path):
    cwd = project(tmp_path)
    init, waited = await one_turn(cwd, mcp_wait=True)
    assert status(init) == "connected", (
        f"{BINARY}: with {cb.MCP_STARTUP_WAIT_ENV} the slow server was {status(init)!r} at init:"
        " the CLI may no longer honour the variable (DECISIONS, #1095)"
    )
    assert "mcp__slow__ping" in init.get("tools", [])
    init, plain = await one_turn(cwd, mcp_wait=False)
    assert status(init) == "pending", (
        f"{BINARY}: without the variable the slow server was {status(init)!r} at init: the CLI"
        " may wait for MCP servers by itself again, and the variable may no longer be needed"
    )
    print(f"mcp wait live OK on {BINARY}: {waited:.1f} s with the wait, {plain:.1f} s without")
