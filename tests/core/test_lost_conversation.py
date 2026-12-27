"""A Claude topic whose transcript is gone says so, and tells Claude (#1811, SPEC §9.8): `BotBridge`
or the real `Runtime` on the fake Zulip, with the real Claude backend on `fake_claude.py`."""

from __future__ import annotations

import asyncio
import os
import shlex
import threading

from test_fork import calls, parent
from test_fork import make_rig as make_rig  # the fixtures
from test_fork import restarts as restarts

from claude_recordings import recording
from zab.backends import claude as cb
from zab.core import presentation as view
from zab.core.peer_context import lost_context
from zab.tools.history import parser

LINE = view.lost_line("claude")
NOTE = "[zab: your own record of this conversation is gone."
NOTICE = "⏹ interrupted by bridge restart; send a message to continue"


def lose(tmp, row) -> None:
    """The session's transcript goes, as Claude Code's own cleanup takes it."""
    path = cb.find_transcript(str(tmp / "account"), row["native_id"], row["workspace"])
    os.remove(path)


async def until(check) -> None:
    async with asyncio.timeout(30):
        while not check():  # noqa: ASYNC110 - subprocesses
            await asyncio.sleep(0.05)


def started(call: dict) -> str:
    """How a run of the CLI got its conversation: `--resume`, or `--session-id` afresh."""
    return "--resume" if "--resume" in call["argv"] else "--session-id"


async def test_a_lost_conversation_is_told_once(make_rig):
    """The line is in the turn's own status message, in its summary too; no message is added.
    `!btw` and `!fork` before that turn are refused in words that are true here."""
    rig = await make_rig("claude")
    row = await parent(rig)
    lose(rig.tmp, row)
    await rig.say("!btw what did I say?")
    refused = "Claude has no completed turn on record here to {} yet."
    btw = rig.bridge.note(refused.format("ask about"))
    await rig.until(lambda: btw in rig.posts("topic"), "the refusal")
    await rig.say("!fork look into it")
    assert rig.posts("topic")[-1] == rig.bridge.note(refused.format("fork from"))

    before = len(rig.posts("topic"))
    await rig.say("what did I ask?")
    await rig.turns(2)
    call = rig.calls()[-1]
    assert started(call) == "--session-id" and row["native_id"] in call["argv"]
    assert call["stdin"].startswith(NOTE) and call["stdin"].endswith("\n\nwhat did I ask?")
    assert f"\nzab history --channel {row['stream_id']} --topic=topic\n\n" in call["stdin"]
    _, status, answer = rig.posts("topic")[before:]  # the message, then the turn's two
    assert status.startswith("✅ **Done**") and LINE in status.split("\n")
    assert LINE not in answer

    await rig.say("and now?")
    await rig.turns(3)
    assert started(rig.calls()[-1]) == "--resume" and NOTE not in rig.calls()[-1]["stdin"]
    assert sum(LINE in post for post in rig.posts("topic")) == 1


def test_the_command_reads_this_topic():
    for topic in ("it's a topic", "✔ done", "--help"):
        command = lost_context({"stream_id": 7, "topic": topic}).splitlines()[1]
        zab, history, *args = shlex.split(command)
        read = parser().parse_args(args)
        assert (zab, history, read.channel, read.topic) == ("zab", "history", "7", topic)


async def test_a_session_whose_first_turn_failed_has_lost_nothing(make_rig, monkeypatch):
    rig = await make_rig("claude")
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_FIXTURE", str(recording("error")))
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_NO_TRANSCRIPT", "1")
    await parent(rig)
    assert rig.ended()[0]["state"] == "failed"
    await rig.say("again")
    await rig.turns(2)
    assert [started(call) for call in rig.calls()] == ["--session-id"] * 2
    assert rig.calls()[-1]["stdin"] == "again"
    assert not any(LINE in post for post in rig.posts("topic"))


async def test_a_fork_without_a_transcript_has_lost_nothing(make_rig, monkeypatch):
    """It starts from the copy of the parent's, again if its first turn left none."""
    rig = await make_rig("claude")
    await parent(rig)
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_NO_TRANSCRIPT", "1")
    await rig.say("!fork look into it")
    await rig.turns(1, "topic ⑂ 1")
    await rig.say("and again", "topic ⑂ 1")
    await rig.turns(2, "topic ⑂ 1")
    runs = [(started(call), call["stdin"]) for call in rig.calls()[1:]]
    assert runs == [("--resume", "look into it"), ("--resume", "and again")]
    assert not any(LINE in post for post in rig.posts("topic ⑂ 1"))


async def test_a_running_turn_attached_in_another_topic_keeps_the_line(make_rig, monkeypatch):
    """Detached before the turn's process existed, so with no line shown. That turn is
    stopped and leaves no transcript, so the next one is told again: the turn that completed
    is the other topic's."""
    rig = await make_rig("claude")
    row = await parent(rig)
    lose(rig.tmp, row)
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_HANG", "graceful")
    find, go = cb.find_transcript, threading.Event()
    monkeypatch.setattr(cb, "find_transcript", lambda *args: go.wait(20) and find(*args))
    await rig.say("what did I ask?")
    running = {"session_id": row["id"], "state": "running"}
    await until(lambda: rig.store.rows("turns", **running))
    (turn,) = rig.store.rows("turns", **running)
    await rig.say("!detach")
    await until(lambda: rig.posts("topic")[-1].startswith("Detached."))
    mark = f"turn_lost:{turn['native_turn_id']}"
    assert not rig.store.has(mark)
    go.set()
    await until(lambda: rig.store.has(mark))
    await rig.say(f"@**Test Bot** !attach {row['native_id']}", "two")
    await rig.running("two")
    await rig.say("!stop", "two")
    await rig.turns(1, "two")
    (status,) = [post for post in rig.posts("two") if post.startswith("⏹ **Stopped**")]
    assert LINE in status
    monkeypatch.delenv("ZAB_FAKE_CLAUDE_HANG")
    await rig.say("and now?", "two")
    await rig.turns(2, "two")
    assert rig.calls()[-1]["stdin"].startswith(NOTE)


async def test_a_restart_before_and_during_the_turn(restarts, monkeypatch):
    """Lost while the bridge is down: the session is reopened without a word, and its next
    message is told. A restart that ends that turn leaves the line under its notice."""
    rig = await restarts("claude")
    await rig.start()
    rig.fake.post_as(20, "@**Test Bot** remember orchid", "topic")
    await rig.turns(1)
    (row,) = rig.store().rows("sessions")
    await rig.stop()
    lose(rig.tmp, row)
    await rig.start()
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_HANG", "1")
    rig.fake.post_as(20, "what did I ask?", "topic")
    await until(lambda: any(LINE in post for post in rig.posts("topic")))
    # its prompt is written, and logged by the fake, after the line's event
    await until(lambda: calls(rig.tmp)[-1]["stdin"].startswith(NOTE))
    await rig.stop()
    monkeypatch.delenv("ZAB_FAKE_CLAUDE_HANG")
    await rig.start()
    await until(lambda: f"{NOTICE}\n{LINE}" in rig.posts("topic"))
