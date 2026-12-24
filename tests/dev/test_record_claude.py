"""`zab dev record-claude` against the fake CLI: a steer that can't be written is recorded and
reported as a mismatch, not lost silently (#660: a steer refused after stdin closed read as
"stdin closed before result#1")."""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys
from dataclasses import replace

import pytest

from claude_recordings import recording
from zab.backends.claude import ClaudeConfig
from zab.dev import record_claude as rc

FAKE = pathlib.Path(__file__).resolve().parents[2] / "src" / "zab" / "testing" / "fake_claude.py"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform == "win32", reason="fake binary needs a shebang"),
]


async def record(tmp_path, steers, fixture="simple"):
    scenario = rc.Scenario("t", ("Reply with pong.",), rc._std, steers=steers)
    argv = [str(FAKE), "-p", "--output-format", "stream-json", "--verbose"]
    argv += ["--input-format", "stream-json", "--replay-user-messages"]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ZAB_FAKE_", "CLAUDE"))}
    env |= {
        "ZAB_FAKE_CLAUDE_FIXTURE": str(recording(fixture)),
        "CLAUDE_CONFIG_DIR": str(tmp_path / "account"),  # never a real one
        "ZAB_FAKE_CLAUDE_NO_TRANSCRIPT": "1",
    }
    return await rc._record_turn(
        scenario,
        argv,
        env=env,
        cwd=str(tmp_path),
        prompt="Reply with pong.",
        steers=list(steers),
        hold_open=0,
    )


async def test_a_steer_after_stdin_closed_is_recorded_and_reported(tmp_path):
    """The `simple` turn ends at its one `result`, where stdin closes: a steer due 0.2 s after
    it is refused. The recording shows it (`stdin-refused`), and the run lists a mismatch."""
    recording, code = await record(tmp_path, (rc.Steer("result#1", "and ping?", 0.2),))
    assert code == 0
    (refused,) = [r for r in recording.records if r["kind"] == "stdin-refused"]
    assert (refused["after"], refused["text"]) == ("result#1", "and ping?")
    (problem,) = recording.problems
    assert problem.startswith("steer refused at ") and "(result#1 + 0.2 s)" in problem
    assert not [r for r in recording.records if r["kind"] == "stdin" and r["text"] == "and ping?"]


async def test_a_steer_whose_trigger_never_comes_is_reported(tmp_path):
    recording, _code = await record(tmp_path, (rc.Steer("result#2", "and ping?"),))
    assert recording.problems == ["steer not written: result#2 never came"]


async def test_a_steer_into_the_final_text_waits_for_no_echo(tmp_path, monkeypatch):
    """#1291: without a thinking block, Claude Code 2.1.311 echoes the prompt only with the
    finished story, when stdin is about to close: a steer that waited for the echo was refused.
    In the recording the steer comes before either, and the fake waits for it there: a steer
    that waits for them never comes. It is taken in by a second loop."""
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_FIXTURE", str(recording("steer_text")))
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_NO_TRANSCRIPT", "1")
    scenario = rc.SCENARIOS["steer_text"]
    (planned,) = scenario.steers
    async with asyncio.timeout(30):
        got, _argv, _prompt, code = await rc.record_scenario(
            replace(scenario, steers=(replace(planned, delay=0.01),)),
            config=ClaudeConfig(binary=str(FAKE)),
            config_dir=str(tmp_path / "account"),
            model="haiku",
            cwd=str(tmp_path),
        )
    assert code == 0 and got.problems == []
    kinds = [r.get("data", {}).get("type", r["kind"]) for r in got.records]
    assert kinds.count("stdin") == kinds.count("result") == 2
    assert kinds.index("stdin", 1) < kinds.index("assistant")


async def test_a_denial_whose_message_is_a_string_is_recorded(tmp_path):
    """#1065: a `system/permission_denied` carries the rejection as a string `message`, which
    steer triggers read as an assistant message's dict, and crashed on (`denial`). The
    recording keeps the event and runs to the turn's end."""
    recording, code = await record(tmp_path, (), fixture="denial")
    assert code == 0 and not recording.problems
    denied = [
        r["data"]
        for r in recording.records
        if r["kind"] == "stdout" and r["data"].get("subtype") == "permission_denied"
    ]
    assert len(denied) == 1 and isinstance(denied[0]["message"], str)
    assert recording.records[-1]["kind"] == "exit"


@pytest.mark.parametrize("name", ["tool_use", "simple"])
async def test_only_the_tool_use_scenario_records_with_the_task_tools(tmp_path, monkeypatch, name):
    """Codex on #1268: `tool_use` asks for `TaskCreate` and `TaskUpdate`, which Claude Code
    2.1.311 offers a current model only with `CLAUDE_CODE_ENABLE_TODO_TOOLS`, and `turn_env`
    removes it unless asked: the scenario asks for it, and the others keep it off."""
    from zab.backends.claude import TODO_TOOLS_ENV

    envs = []

    async def recorded(scenario, argv, *, env, **_kw):
        envs.append(env)
        return rc.Recording(), 0

    monkeypatch.setattr(rc, "_record_turn", recorded)
    monkeypatch.setenv(TODO_TOOLS_ENV, "1")  # an inherited value never decides it
    await rc.record_scenario(
        rc.SCENARIOS[name],
        config=ClaudeConfig(binary=str(FAKE)),
        config_dir=str(tmp_path / "account"),
        model="haiku",
        cwd=str(tmp_path),
    )
    want = "1" if name == "tool_use" else None
    assert [env.get(TODO_TOOLS_ENV) for env in envs] == [want] * len(rc.SCENARIOS[name].prompts)


def two_turns(tmp_path, monkeypatch, first: list[dict], name: str) -> ClaudeConfig:
    """The fake CLI, replaying `first` as a session's first turn and `name`'s recording as the
    resumed one."""
    (tmp_path / "first.jsonl").write_text("".join(json.dumps(r) + "\n" for r in first))
    claude = tmp_path / "claude"
    claude.write_text(
        "#!/bin/sh\n"
        f'export ZAB_FAKE_CLAUDE_FIXTURE="{tmp_path / "first.jsonl"}"\n'
        f'case " $* " in *" --resume "*) ZAB_FAKE_CLAUDE_FIXTURE="{recording(name)}";; esac\n'
        f'exec "{FAKE}" "$@"\n'
    )
    claude.chmod(0o755)
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_NO_TRANSCRIPT", "1")
    monkeypatch.setattr(rc, "STOP_AFTER_S", 0.05)
    return ClaudeConfig(binary=str(claude))


def simple() -> list[dict]:
    with recording("simple").open(encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def tasks(*listed: dict) -> dict:
    data = {"type": "system", "subtype": "background_tasks_changed", "tasks": list(listed)}
    return {"kind": "stdout", "t": 1.0, "data": data}


COMMAND = {"task_id": "b1", "task_type": "local_bash"}
HANG = {"kind": "hang"}


STOPPED_FIRST = ("background_resume", "steer_resume")


@pytest.mark.parametrize("name", STOPPED_FIRST)
async def test_the_first_turn_is_stopped_after_its_result(tmp_path, monkeypatch, name):
    """#1291: Claude Code 2.1.311 holds a turn while its background command runs, so the first
    turn is interrupted once it has answered, and the second one is the recording."""
    first = [r for r in simple() if r["kind"] != "exit"]
    first.insert(-1, tasks(COMMAND))
    config = two_turns(tmp_path, monkeypatch, [*first, HANG], name)
    async with asyncio.timeout(30):  # unstopped, the first turn never ends
        got, argv, _prompt, code = await rc.record_scenario(
            rc.SCENARIOS[name],
            config=config,
            config_dir=str(tmp_path / "account"),
            model="haiku",
            cwd=str(tmp_path),
        )
    assert code == 0 and got.problems == [] and "--resume" in argv
    results = [r["data"] for r in got.records if r.get("data", {}).get("type") == "result"]
    assert [r["num_turns"] == 0 for r in results] == [True, False]


@pytest.mark.parametrize(
    ("listed", "exits"),
    [
        ([], False),  # the agent started no command, and the CLI was slow to exit
        ([tasks({**COMMAND, "parent_task_id": "a1"})], False),  # a sub-agent's
        ([tasks({**COMMAND, "task_type": "local_agent"})], False),  # a sub-agent, no command
        ([tasks(COMMAND), tasks()], False),  # it had ended
        ([tasks(COMMAND)], True),  # the CLI had
    ],
)
async def test_a_first_turn_with_no_command_running_is_a_mismatch(
    tmp_path, monkeypatch, listed, exits
):
    """The recording then lacks what it is for, however many results it has (Codex on #1706)."""
    first = [*(r for r in simple() if r["kind"] != "exit"), HANG]
    first[-2:-2] = listed
    if exits:
        first.pop()
    config = two_turns(tmp_path, monkeypatch, first, "background_resume")
    if exits:
        monkeypatch.setattr(rc, "STOP_AFTER_S", 1.0)  # the fake has exited by then
    async with asyncio.timeout(30):
        got, *_ = await rc.record_scenario(
            rc.SCENARIOS["background_resume"],
            config=config,
            config_dir=str(tmp_path / "account"),
            model="haiku",
            cwd=str(tmp_path),
        )
    assert got.problems == ["the first turn had no background command running at its stop"]


def test_no_other_scenarios_first_turn_is_stopped():
    assert tuple(s.name for s in rc.SCENARIOS.values() if s.stop_first_turn) == STOPPED_FIRST


def test_the_recorders_line_shows_the_results_length_and_none_of_its_text(
    tmp_path, monkeypatch, capsys
):
    """The review of #1696, N1: nothing of that line is scrubbed, a tool's name neither."""
    records = simple()
    for r in records:
        if r.get("data", {}).get("type") == "result":
            r["data"]["result"] = "alice at 10.1.2.3"
    names = ("Bash", "mcp__alice__search")
    call = {"content": [{"type": "tool_use", "id": n, "name": n, "input": {}} for n in names]}
    message = {"type": "assistant", "message": call}
    records.insert(-2, {"kind": "stdout", "t": 1.0, "data": message})
    config = two_turns(tmp_path, monkeypatch, records, "simple")
    argv = ["--config-dir", str(tmp_path / "account"), "--binary", config.binary]
    assert rc.main([*argv, "--out", str(tmp_path / "out"), "--scenario", "simple"]) == 0
    said = "".join(capsys.readouterr())
    assert "results=1 is_error=False" in said and "result=17 characters" in said
    assert "tools=['Bash', 'mcp__…']" in said
    assert "alice" not in said and "10.1.2.3" not in said


def test_a_recording_that_the_scrubber_refuses_is_not_written(tmp_path, monkeypatch, capsys):
    """#1291: a tool's input may have any key, and the scrubber rewrites none. The record's number
    is its line in the raw file; its key is never shown."""
    records = simple()
    block = {"type": "tool_use", "id": "t", "name": "X", "input": {"alice@example.org": 1}}
    message = {"type": "assistant", "message": {"content": [block]}}
    records.insert(1, {"kind": "stdout", "t": 1.0, "data": message})
    config = two_turns(tmp_path, monkeypatch, records, "simple")
    argv = ["--config-dir", str(tmp_path / "account"), "--binary", config.binary]
    assert rc.main([*argv, "--out", str(tmp_path / "out"), "--scenario", "simple"]) == 1
    (raw,) = (tmp_path / "out").rglob("*.jsonl")
    assert raw.parent.name == "raw"
    (line,) = [i for i, x in enumerate(raw.read_text().split("\n"), 1) if "alice" in x]
    said = "".join(capsys.readouterr())
    assert (
        f"MISMATCH: {raw.parent.parent / raw.name}: refused by the scrubber: record {line}: "
        in said
    )
    assert "] nothing written to " in said and "] wrote " not in said and "alice" not in said


def test_only_an_assistant_messages_tool_calls_are_triggers():
    """The names `on_object` fires `tool_use:<name>` for: an assistant message's `tool_use`
    blocks only, whatever the shape of another object's `message` (#1065)."""
    call = {"type": "tool_use", "name": "Bash", "id": "t1", "input": {}}
    assert rc.tool_calls({"type": "assistant", "message": {"content": [call, "x", None]}}) == [
        "Bash"
    ]
    for obj in (
        {"type": "system", "subtype": "permission_denied", "message": "denied"},
        {"type": "user", "message": {"content": [call]}},
        {"type": "assistant", "message": "text"},
        {"type": "assistant", "message": {"content": "text"}},
        {"type": "assistant"},
    ):
        assert rc.tool_calls(obj) == []
