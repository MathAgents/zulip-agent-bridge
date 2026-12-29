"""The Claude side question (`!btw`, issue #716, SPEC §9.10): one `claude -p` process on a
copy of the conversation that is never saved, with no hooks, and in which every tool use is
refused while the request keeps the turn's tools, so that its prefix is read from the prompt
cache (#1096); the session's transcript, settings and running turn are untouched, and no event
reaches the core."""

from __future__ import annotations

import asyncio
import json
import os
import re

import pytest

from backends.claude_backend_helpers import calls, drain, make_backend
from claude_recordings import FIXTURES, recording
from zab.backends import claude as cb
from zab.core.types import GitIdentity, SessionSpec, TurnCompleted, UserInput
from zab.testing import fake_claude as fc

pytestmark = pytest.mark.contract
QUESTION = "what was the codeword?"


def read(path) -> bytes:
    with open(path, "rb") as f:
        return f.read()


async def started(home):
    backend = make_backend(home)
    await backend.start()
    await backend._events.get()
    return backend


async def session_with_a_turn(backend, home) -> str:
    info = await backend.create_session(SessionSpec(cwd=str(home["work"]), name="topic"))
    await backend.start_turn(info.native_id, UserInput(text="remember orchid", client_id="1"))
    await drain(backend, extra=1)  # and its UsageUpdated
    return info.native_id


def side_calls(home) -> list[dict]:
    if not home["log"].exists():
        return []
    return [c for c in calls(home) if "--no-session-persistence" in c.get("argv", [])]


def test_every_flag_of_the_side_question_is_in_the_pinned_help():
    """`claude --help` as recorded (`help.txt`, at `claude_recordings.RECORDED`)."""
    help_text = " ".join((FIXTURES / "help.txt").read_text().split())  # unwrapped
    offered = set(re.findall(r"(?<![\w-])--[a-z][a-zA-Z-]+", help_text))  # --allowedTools too
    config = cb.ClaudeConfig(allowed_tools=["Read"], disallowed_tools=["WebSearch"])
    settings = cb.SessionSettings(approval="bypassPermissions", model="opus", effort="high")
    argv = cb.build_side_argv(config, settings, "s-id", context_prompt="ctx")
    flags = {a for a in argv if a.startswith("--")}
    assert flags <= offered, flags - offered
    # #1096: the request keeps the session's tools and MCP servers, so no tool switch at all
    for flag in ("--tools", "--strict-mcp-config", "--mcp-config", "--session-id"):
        assert flag not in argv
    assert json.loads(argv[argv.index("--settings") + 1]) == {
        "disableAllHooks": True,  # no hooks: no session of its own
        "permissions": {"ask": ["*"]},  # every tool use asks, and the prompts are refused
        "sandbox": {"autoAllowBashIfSandboxed": False},  # no sandbox allow (review of #1104)
        **cb.ISOLATED,  # the turn's (#1943)
    }
    assert argv[argv.index("--permission-prompts") + 1] == "none"
    assert argv.count("--permission-mode") == 1  # the side question's, not the session's
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk" == cb.SIDE_QUESTION_MODE
    assert "dontAsk" in help_text


#: Where a side question's argv may differ from its session's turn: how the session is named
#: and saved, how the prompt goes in, the permission mode (not part of the cached prefix, and
#: the side question's own, `SIDE_QUESTION_MODE`), and the side question's own settings.
#: Everything else shapes the API request and must be the turn's (#1096).
TURN_ONLY = {
    "--session-id": 1,
    "--resume": 1,
    "--input-format": 1,
    "--replay-user-messages": 0,
    "--permission-mode": 1,
}
SIDE_ONLY = {
    "--resume": 1,
    "--fork-session": 0,
    "--no-session-persistence": 0,
    "--permission-mode": 1,
}


def request_shaping(argv: list[str], own: dict[str, int]) -> tuple[list[str], dict]:
    """The argv without `own`'s flags (each with its number of values) and `--settings`, and
    the parsed `--settings`."""
    out, settings, i = [], {}, 1  # argv[0], the binary, is the same
    while i < len(argv):
        if argv[i] in own:
            i += 1 + own[argv[i]]
        elif argv[i] == "--settings":
            settings = json.loads(argv[i + 1])
            i += 2
        else:
            out.append(argv[i])
            i += 1
    return out, settings


@pytest.mark.parametrize("attribution", [True, False])
@pytest.mark.parametrize("steer", [True, False])
def test_the_side_question_sends_the_request_of_a_turn(attribution, steer):
    """#1096: the prompt cache reads a prefix only when tools, system prompt and messages are
    the same, so every flag of a resumed turn that shapes the request is in the side question's
    argv, with the same values in the same order; a flag added to the turn fails here until the
    side question has it too, or it is named above as the turn's own. Measured on 2.1.311: the
    old `--tools "" --strict-mcp-config` wrote 23,052 tokens to the cache and read 658, this
    argv wrote 513 and read 33,754 (DECISIONS)."""
    config = cb.ClaudeConfig(
        binary="/opt/claude",
        steer=steer,
        allowed_tools=["Bash(git status)"],
        disallowed_tools=["WebSearch", "WebFetch"],
    )
    settings = cb.SessionSettings(approval="bypassPermissions", model="opus", effort="high")
    turn = cb.build_argv(
        config,
        settings,
        session_id="s-id",
        resume=True,
        context_prompt="the context prompt",
        commit_attribution=attribution,
        memory="/home/u/.claude/zab-memory/m",
    )
    side = cb.build_side_argv(
        config,
        settings,
        "s-id",
        context_prompt="the context prompt",
        commit_attribution=attribution,
        memory="/home/u/.claude/zab-memory/m",
    )
    assert side[0] == turn[0] == "/opt/claude"
    turn_flags, turn_settings = request_shaping(turn, TURN_ONLY)
    side_flags, side_settings = request_shaping(side, SIDE_ONLY)
    assert side_flags == turn_flags
    assert "--append-system-prompt" in side_flags  # what a compaction renders again
    assert set(cb.ACCOUNT_TOOLS) < set(side_flags)  # #1943
    assert cb.ISOLATED.items() <= turn_settings.items()
    assert turn.count("--settings") == side.count("--settings") == 1  # one, merged (#1113)
    # the commit attribution and the memory directory, whose MEMORY.md is in the system prompt
    assert turn_settings.items() <= side_settings.items()
    assert turn_settings["autoMemoryDirectory"] == "/home/u/.claude/zab-memory/m"
    assert {k: v for k, v in side_settings.items() if k not in turn_settings} == {
        "disableAllHooks": True,
        "permissions": {"ask": ["*"]},
        "sandbox": {"autoAllowBashIfSandboxed": False},
    }
    assert turn[turn.index("--permission-mode") + 1] == "bypassPermissions"
    assert side[side.index("--permission-mode") + 1] == "dontAsk"


def test_the_side_settings_add_the_commit_attribution_of_the_turn():
    assert json.loads(cb.side_question_settings(commit_attribution=False)) == {
        **cb.SIDE_QUESTION_SETTINGS,
        "attribution": {"commit": ""},
    }
    assert json.loads(cb.side_question_settings()) == cb.SIDE_QUESTION_SETTINGS


def test_the_side_settings_turn_off_the_sandboxs_own_allow():
    """The review of #1104: with `sandbox.enabled` in a workspace's `.claude/settings.json` and
    the sandbox's helpers installed, 2.1.311 allowed a sandboxed Bash command without asking,
    the ask rule notwithstanding (`autoAllowBashIfSandboxed` is true by default); a side question
    wrote a file. Off in the side question's `--settings`, which take precedence over the user's
    and the workspace's files, it was refused, in every mode tried (DECISIONS, 2026-11-21)."""
    assert cb.SIDE_QUESTION_SETTINGS == {
        "disableAllHooks": True,
        "permissions": {"ask": ["*"]},
        "sandbox": {"autoAllowBashIfSandboxed": False},
    }
    assert json.loads(cb.side_question_settings())["sandbox"] == {"autoAllowBashIfSandboxed": False}


async def test_a_side_question_answers_from_the_session_and_saves_nothing(home):
    backend = await started(home)
    sid = await session_with_a_turn(backend, home)
    transcript = cb.find_transcript(str(home["account"]), sid, str(home["work"]))
    before = read(transcript)
    projects = sorted(os.listdir(home["account"] / "projects"))
    settings = backend._sessions[sid].settings

    answer = await backend.side_question(sid, QUESTION, timeout_s=30)
    assert answer == "pong"  # the fixture's result
    (call,) = side_calls(home)
    argv = call["argv"]
    assert argv[argv.index("--resume") + 1] == sid  # the session itself: nothing copied
    assert call["stdin"] == cb.SIDE_QUESTION_FRAME + QUESTION
    assert call["cwd"] == str(home["work"])
    assert call["env"]["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"  # connectors off, as a turn
    assert call["env"]["ZAB_BOT"] is None and call["env"]["GIT_AUTHOR_NAME"] is None
    assert call["env"]["CLAUDE_CODE_MCP_STARTUP_WAIT_MS"] == "30000"  # as a turn (#1095, #1096)
    assert call["env"][cb.TODO_TOOLS_ENV] is None  # no task tools, as a turn by default (#1065)
    assert argv[argv.index("--model") + 1] == "haiku"  # the session's model
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"  # not the session's
    assert read(transcript) == before  # never saved
    assert sorted(os.listdir(home["account"] / "projects")) == projects
    assert backend._sessions[sid].settings == settings
    assert backend._events.empty()  # no event for the core
    assert not backend._side_questions


async def test_a_side_question_while_a_turn_runs_leaves_it_running(home, monkeypatch):
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_FIXTURE", str(recording("simple")))
    backend = await started(home)
    sid = await session_with_a_turn(backend, home)
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_HANG", "1")  # the next turn runs until stopped
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_SIDE_FIXTURE", str(recording("simple")))
    await backend.start_turn(sid, UserInput(text="long work", client_id="2"))
    session = backend._sessions[sid]
    async with asyncio.timeout(10):
        while session.turn is None:  # noqa: ASYNC110 - the turn's process starts
            await asyncio.sleep(0.02)
    monkeypatch.delenv("ZAB_FAKE_CLAUDE_HANG")  # read by the side question's process

    assert await backend.side_question(sid, QUESTION, timeout_s=30) == "pong"
    argv = side_calls(home)[-1]["argv"]
    assert argv[argv.index("--resume") + 1] == sid  # the live session, its progress included
    assert session.busy and session.turn is not None and session.turn.group_alive()
    assert not any(isinstance(e, TurnCompleted) for e in list(backend._events._queue))
    await backend.interrupt(sid)
    await drain(backend)


async def test_a_session_with_no_completed_turn_is_refused(home, monkeypatch):
    backend = await started(home)
    info = await backend.create_session(SessionSpec(cwd=str(home["work"]), name="topic"))
    with pytest.raises(ValueError, match="no completed turn"):
        await backend.side_question(info.native_id, QUESTION, timeout_s=30)
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_HANG", "1")
    await backend.start_turn(info.native_id, UserInput(text="first", client_id="1"))
    session = backend._sessions[info.native_id]
    async with asyncio.timeout(10):
        while session.turn is None:  # noqa: ASYNC110
            await asyncio.sleep(0.02)
    with pytest.raises(ValueError, match="no completed turn"):  # its first turn still runs
        await backend.side_question(info.native_id, QUESTION, timeout_s=30)
    assert not side_calls(home)
    await backend.interrupt(info.native_id)
    await drain(backend)


async def test_a_side_question_that_times_out_is_stopped(home, monkeypatch):
    backend = await started(home)
    sid = await session_with_a_turn(backend, home)
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_HANG", "1")
    with pytest.raises(TimeoutError):
        await backend.side_question(sid, QUESTION, timeout_s=1)
    assert not backend._side_questions  # the process group is gone, the task reaped
    assert not backend._sessions[sid].busy


async def test_the_last_non_empty_result_is_the_answer(home, monkeypatch):
    """Resuming a session whose turn ran a background command: the CLI's task notification
    and an empty `result` come first, then the answer in a second one (recorded on 2.1.311)."""
    backend = await started(home)
    sid = await session_with_a_turn(backend, home)
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_SIDE_FIXTURE", str(recording("background_resume")))
    answer = await backend.side_question(sid, QUESTION, timeout_s=30)
    assert answer.startswith("I started the background command `sleep 240; echo built")


async def test_a_failed_result_is_one_line(home, monkeypatch):
    backend = await started(home)
    sid = await session_with_a_turn(backend, home)
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_SIDE_FIXTURE", str(recording("error")))
    with pytest.raises(ValueError, match=r"^Claude couldn't answer \(other\): There's an issue"):
        await backend.side_question(sid, QUESTION, timeout_s=30)


LOGIN = r"^This agent isn't connected to your Claude subscription yet: send me !login"


def signed_out(home, text: str, error: str = "authentication_failed") -> str:
    """A side question's stream that fails, by default on sign-in, in the CLI's shape (the
    `error` fixture up to `init`, then `fake_claude.error_records`): the API-error message with
    that `error` code, the failed `result`, exit 1. The fixture's path."""
    records = [json.loads(line) for line in recording("error").read_text().splitlines()]
    init = next(i for i, r in enumerate(records) if (r.get("data") or {}).get("subtype") == "init")
    tail = fc.error_records(records[init]["t"], text, error=error)
    fixture = home["work"].parent / "side-signed-out.jsonl"
    fixture.write_text("".join(json.dumps(r) + "\n" for r in [*records[: init + 1], *tail]))
    return str(fixture)


@pytest.mark.parametrize(
    "text",
    [
        "Failed to authenticate: OAuth session expired and could not be refreshed",
        "Invalid bearer token",
    ],
    ids=["failed-to-authenticate", "invalid-bearer-token"],
)
async def test_a_side_questions_sign_in_failure_asks_for_login(home, monkeypatch, text):
    """#1439: the `!login` sentence, never the error's first line. The API-error code says it too
    (the next test)."""
    backend = await started(home)
    sid = await session_with_a_turn(backend, home)
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_SIDE_FIXTURE", signed_out(home, text))
    with pytest.raises(ValueError, match=LOGIN):
        await backend.side_question(sid, QUESTION, timeout_s=30)


@pytest.mark.parametrize(
    ("result", "status"),
    [("Request failed", None), ("", None), ("", 404)],
    ids=["generic", "empty", "missing-model"],
)
async def test_a_side_questions_sign_in_failure_on_stderr_asks_for_login(
    home, monkeypatch, result, status
):
    """Codex rounds 1 and 3 on #1633: the `result` says nothing of a sign-in, only stderr does;
    also where its status is a missing model's."""
    backend = await started(home)
    sid = await session_with_a_turn(backend, home)
    fixture = home["work"].parent / "side-stderr.jsonl"
    _message, failed, end = fc.error_records(0.0, result, error="unknown", status=status)
    stderr = {"kind": "stderr", "t": 0.0, "line": "API Error: 401 Unauthorized"}
    fixture.write_text("".join(json.dumps(r) + "\n" for r in [failed, stderr, end]))
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_SIDE_FIXTURE", str(fixture))
    with pytest.raises(ValueError, match=LOGIN):
        await backend.side_question(sid, QUESTION, timeout_s=30)


@pytest.mark.parametrize(
    ("error", "text", "said"),
    [
        # 2.1.283's text with none of `_AUTH_RE`'s words, shown as `other` before #1565
        ("authentication_failed", "Authentication required · Sign in again to continue", LOGIN),
        ("rate_limit", "You've hit your monthly spend limit.", r".*answer\. Usage limit reached"),
        # a model that needs credits is no limit, as for a turn (#1077)
        ("rate_limit", fc.CREDITS_TEXT, r".*answer \(other\): Fable requires usage credits"),
    ],
    ids=["sign-in", "spend-limit", "credits"],
)
async def test_a_side_question_reads_the_api_error_code(home, monkeypatch, error, text, said):
    """#1565: `!btw` classifies a failure as a turn does, by the API error's code too."""
    backend = await started(home)
    sid = await session_with_a_turn(backend, home)
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_SIDE_FIXTURE", signed_out(home, text, error))
    with pytest.raises(ValueError, match=said):
        await backend.side_question(sid, QUESTION, timeout_s=30)


async def test_a_fork_whose_first_turn_never_ran_is_asked_from_its_copy(home):
    backend = await started(home)
    sid = await session_with_a_turn(backend, home)
    child_cwd = home["work"] / "child"
    child_cwd.mkdir()
    child = await backend.fork_session(sid, SessionSpec(cwd=str(child_cwd), name="topic ⑂ 1"))
    assert await backend.side_question(child.native_id, QUESTION, timeout_s=30) == "pong"
    argv = side_calls(home)[-1]["argv"]
    assert argv[argv.index("--resume") + 1] == cb.fork_copy_id(child.native_id)
    copy = cb.fork_copy_path(str(home["account"]), child.native_id)
    assert await asyncio.to_thread(os.path.exists, copy)  # kept for the fork's first turn


async def test_a_side_question_takes_the_sessions_context_identity_and_connectors(home):
    """#1096: the turn's context prompt and commit attribution, and the turn's claude.ai
    connectors and task tools (#1065), which change the tools in the request; the commit
    identity itself stays out."""
    backend = make_backend(home, claudeai_connectors=True, task_tools=True)
    await backend.start()
    await backend._events.get()
    who = GitIdentity("Claude · alice", "claude-alice-bot@example.zulipchat.com")
    spec = SessionSpec(cwd=str(home["work"]), name="topic", context_prompt="ctx", git_identity=who)
    info = await backend.create_session(spec)
    await backend.start_turn(info.native_id, UserInput(text="remember orchid", client_id="1"))
    await drain(backend, extra=1)
    (turn,) = [c for c in calls(home) if c not in side_calls(home) and "-p" in c["argv"]]

    assert await backend.side_question(info.native_id, QUESTION, timeout_s=30) == "pong"
    (call,) = side_calls(home)
    argv = call["argv"]
    assert argv[argv.index("--append-system-prompt") + 1] == "ctx"
    side_settings = json.loads(argv[argv.index("--settings") + 1])
    assert side_settings["attribution"] == {"commit": ""}  # as the turn's NO_COMMIT_ATTRIBUTION
    assert json.loads(cb.NO_COMMIT_ATTRIBUTION).items() <= side_settings.items()
    turn_settings = json.loads(turn["argv"][turn["argv"].index("--settings") + 1])
    assert side_settings["autoMemoryDirectory"] == turn_settings["autoMemoryDirectory"]  # #1113
    assert call["env"]["ENABLE_CLAUDEAI_MCP_SERVERS"] is None  # connectors on, as in the turn
    assert turn["env"]["ENABLE_CLAUDEAI_MCP_SERVERS"] is None
    assert call["env"][cb.TODO_TOOLS_ENV] == turn["env"][cb.TODO_TOOLS_ENV] == "1"
    assert call["env"]["GIT_AUTHOR_NAME"] is None and turn["env"]["GIT_AUTHOR_NAME"] == who.name
