"""`zab dev claude-turn` (SPEC §13.1) against the fake CLI."""

from __future__ import annotations

import json
import pathlib
import sys

import pytest

from claude_recordings import recording
from zab.dev import claude_turn

ROOT = pathlib.Path(__file__).resolve().parents[2]
FAKE = ROOT / "src" / "zab" / "testing" / "fake_claude.py"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform == "win32", reason="fake binary needs a shebang"),
]


@pytest.mark.parametrize("flag", [False, True])
def test_task_tools_reach_the_turns_environment(tmp_path, monkeypatch, capsys, flag):
    """#1291 (Codex on #1268): `--task-tools` passes `task_tools` to `turn_env`, as the bridge's
    `[backends.claude] task_tools` does, so that the driver can run a turn with the task tools
    (SPEC §9.1, §9.4). Without it an inherited `CLAUDE_CODE_ENABLE_TODO_TOOLS` is removed, as in
    a bridge turn with the switch off."""
    log = tmp_path / "calls.jsonl"
    account = tmp_path / "account"
    account.mkdir()
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_FIXTURE", str(recording("simple")))
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("CLAUDE_CODE_ENABLE_TODO_TOOLS", "inherited")
    argv = ["Reply with pong.", "--config-dir", str(account), "--binary", str(FAKE)]
    argv += ["--cwd", str(tmp_path), *(["--task-tools"] if flag else [])]
    assert claude_turn.main(argv) == 0
    (call,) = [json.loads(line) for line in log.read_text().splitlines()]
    assert call["env"]["CLAUDE_CODE_ENABLE_TODO_TOOLS"] == ("1" if flag else None)
    assert "✅ Done" in capsys.readouterr().out
