"""Claude mid-turn steering (`[backends.claude] steer`; PM on issue #36, Fri Oct 9).

The parser over the `steer_*` recordings (`zab dev record-claude`; `claude_recordings` has their
versions), `StreamInput`'s rule for closing stdin, and the backend end to end against
`fake_claude.py`.
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys
from dataclasses import replace

import pytest

from backends.claude_backend_helpers import FAKE, calls, drain, make_backend
from claude_recordings import recording
from zab.backends import claude as cb
from zab.backends import claude_stream as cs
from zab.core.types import (
    ItemCompleted,
    ItemKind,
    ItemStarted,
    ItemStatus,
    SessionSettings,
    SessionSpec,
    SteerRejected,
    TurnCompleted,
    TurnStarted,
    TurnStatus,
    UserInput,
)


def load(name: str, version: str = "") -> list[dict]:
    path = recording(name, version)
    return [json.loads(line) for line in path.read_text().splitlines()]


def stdout(records: list[dict]) -> list[dict]:
    return [r["data"] for r in records if r["kind"] == "stdout"]


def results(name: str, version: str = "") -> list[dict]:
    return [o for o in stdout(load(name, version)) if o.get("type") == "result"]


def replay(name: str, *, multi_result: bool = True, upto: int | None = None, code: int = 0):
    objects = stdout(load(name))[:upto]
    sid = "11111111-2222-4333-8444-555555555555"
    parser = cs.StreamParser(sid, cb.new_turn_id(sid), multi_result=multi_result)
    events = [ev for obj in objects for ev in parser.feed(obj)]
    return parser, events + parser.finish(code, "")


def completions(events: list) -> list[TurnCompleted]:
    return [e for e in events if isinstance(e, TurnCompleted)]


# ---------------------------------------------------------------------------- the fixtures


def test_the_fixtures_show_when_a_steer_is_taken_in():
    """What Claude Code does with a second line (DECISIONS): its echo (`isReplay`, zab's uuid)
    comes when the model takes it in, and only a steer that misses a loop gets a further result."""
    for name, n in (("steer_tool", 1), ("steer_text", 2), ("steer_after_result", 2)):
        records = load(name)
        steer = [r for r in records if r["kind"] == "stdin"][1]
        echoes = [o["uuid"] for o in stdout(records) if o.get("isReplay")]
        assert steer["uuid"] in echoes and len(results(name)) == n
        assert steer["uuid"] in results(name)[-1]["user_message_uuids"]
    # during a tool call: written at 4.0 s, taken in after the call's result at 22.1 s
    records = load("steer_tool")
    steer_t = [r for r in records if r["kind"] == "stdin"][1]["t"]
    echo_t = [r["t"] for r in records if r["kind"] == "stdout" and r["data"].get("isReplay")][1]
    assert echo_t - steer_t > 15
    # while the final text is written, 3.2 s before it was finished: the prompt's echo comes only
    # with that text, and that loop's result lists the prompt alone
    records = load("steer_text")
    prompt, steer = [r for r in records if r["kind"] == "stdin"]
    seen = [r.get("data", {}).get("type", r["kind"]) for r in records]
    assert records.index(steer) < seen.index("user") < seen.index("assistant")
    assert [r["user_message_uuids"] for r in results("steer_text")] == [
        [prompt["uuid"]],
        [steer["uuid"]],
    ]
    # a resume with a stopped task's notification: the held empty result, then one real result
    first, last = results("steer_resume")
    assert first["num_turns"] == 0 and not first["result"] and last["num_turns"] > 0


def test_a_steer_during_a_tool_call_is_answered_in_the_one_result():
    parser, events = replay("steer_tool")
    done = completions(events)
    assert len(done) == 1 and done[0].status is TurnStatus.COMPLETED
    assert "steered" in done[0].final_text
    # an echo of a line zab wrote is no event, and not "the last user text" of an error
    echo_obj = next(o for o in stdout(load("steer_tool")) if o.get("isReplay"))
    assert parser.feed({**echo_obj, "message": {"content": [{"type": "text", "text": "x"}]}}) == []
    assert parser._last_user_text is None


def steer_echoes(events: list) -> list[ItemCompleted]:
    return [
        e for e in events if isinstance(e, ItemCompleted) and e.item.kind is ItemKind.USER_MESSAGE
    ]


@pytest.mark.parametrize("name", ["steer_tool", "steer_text", "steer_after_result"])
def test_the_echo_of_a_steer_reports_that_claude_took_it_in(name):
    """#654: the parser reports a steer's echo, which comes when the model takes the steer in,
    as the steer's `ItemCompleted(USER_MESSAGE)`: the core marks its message read then. The
    prompt's echo is no event. During a tool call, the echo follows the call's result."""
    records = load(name)
    _prompt, steer = [r for r in records if r["kind"] == "stdin"]
    sid = "11111111-2222-4333-8444-555555555555"
    tid = cb.new_turn_id(sid)
    parser = cs.StreamParser(sid, tid, multi_result=True, steers={steer["uuid"]: "c2"})
    events = [ev for obj in stdout(records) for ev in parser.feed(obj)]
    (echo,) = steer_echoes(events)
    assert (echo.turn_id, echo.item.client_id, echo.item.text) == (tid, "c2", steer["text"])
    if name == "steer_tool":
        commands = [
            e for e in events if isinstance(e, ItemCompleted) and e.item.kind is ItemKind.COMMAND
        ]
        assert events.index(echo) == events.index(commands[0]) + 1  # just after `sleep 20` ends
    # without the steer's uuid (the prompt's, or an echo of another line) there is none
    plain = cs.StreamParser(sid, tid, multi_result=True)
    assert not steer_echoes([ev for obj in stdout(records) for ev in plain.feed(obj)])


@pytest.mark.parametrize("name", ["steer_tool", "steer_text", "steer_after_result"])
def test_a_steer_a_result_lists_without_its_echo_is_reported_once(name):
    """Review of #658: `StreamInput` counts a steer listed in a result's `user_message_uuids` as
    delivered even without its echo, so the parser reports it there, and only once (the test
    above has both, echo and listing)."""
    records = load(name)
    _prompt, steer = [r for r in records if r["kind"] == "stdin"]
    objects = [o for o in stdout(records) if not (o.get("isReplay") and o["uuid"] == steer["uuid"])]
    sid = "11111111-2222-4333-8444-555555555555"
    parser = cs.StreamParser(
        sid, cb.new_turn_id(sid), multi_result=True, steers={steer["uuid"]: "c2"}
    )
    events, at = [], None
    for obj in objects:
        events += parser.feed(obj)
        if at is None and steer_echoes(events):
            at = obj
    (echo,) = steer_echoes(events)
    assert echo.item.client_id == "c2" and echo.item.text is None
    assert at["type"] == "result" and steer["uuid"] in at["user_message_uuids"]


def test_a_running_command_is_in_progress_from_its_start():
    """#654: the status message times a running step from its `ItemStarted`, which the parser
    emits, `IN_PROGRESS`, at the `tool_use`: before the command starts (`task_started`)."""
    sid = "11111111-2222-4333-8444-555555555555"
    parser = cs.StreamParser(sid, cb.new_turn_id(sid))
    seen = {}  # of the first command, `sleep 20`
    for record in load("steer_tool"):
        if record["kind"] != "stdout":
            continue
        if record["data"].get("subtype") == "task_started":
            seen.setdefault("task", record["t"])
        for ev in parser.feed(record["data"]):
            if isinstance(ev, ItemStarted) and ev.item.kind is ItemKind.COMMAND:
                seen.setdefault("item", (record["t"], ev.item.status))
    assert seen["item"][1] is ItemStatus.IN_PROGRESS and seen["item"][0] < seen["task"]


@pytest.mark.parametrize("name", ["steer_text", "steer_after_result"])
def test_every_result_of_a_steered_turn_is_posted_in_order(name):
    """Item 3: a late steer's loop ends in its own result; the turn's text is both."""
    texts = [r["result"] for r in results(name)]
    parser, events = replay(name)
    done = completions(events)
    assert len(done) == 2  # one per result; the backend keeps the last
    assert done[0].final_text == texts[0]
    assert done[-1].final_text == texts[0] + "\n\n" + texts[1]
    out = sum(r["usage"]["output_tokens"] for r in results(name))
    assert done[-1].usage.output_tokens == out
    for field, key in (("cache_read", "cache_read"), ("cache_write", "cache_creation")):
        counts = [r["usage"][f"{key}_input_tokens"] for r in results(name)]
        assert getattr(done[-1].usage, f"{field}_tokens") == sum(counts)  # each its loop's (#1099)
    assert done[-1].usage.cost_usd == results(name)[-1]["total_cost_usd"]  # already a total
    assert parser.info.result == results(name)[-1]  # `modelUsage` adds up: for `!usage`
    # without multi_result (the flag off) a second result would stand alone: only the last text
    _parser, events = replay(name, multi_result=False)
    assert completions(events)[-1].final_text == texts[1]


def test_a_steered_resume_keeps_holding_the_empty_preamble_result():
    """#190 with stream-json input: the stopped task's empty `num_turns: 0` result still does
    not end the turn; the prompt and the steer are answered together."""
    answer = results("steer_resume")[-1]["result"]
    _parser, events = replay("steer_resume")
    done = completions(events)
    assert len(done) == 1 and done[0].final_text == answer and "steered" in answer
    # its counts are the answer's loop: the preamble's `modelUsage`, restored, is left out
    usage, last = done[0].usage, results("steer_resume")[-1]["usage"]
    assert (usage.cache_write_tokens, usage.cache_read_tokens, usage.output_tokens) == (
        last["cache_creation_input_tokens"],
        last["cache_read_input_tokens"],
        last["output_tokens"],
    )


def test_a_further_loop_without_a_result_fails_the_turn_with_what_it_had():
    objects = stdout(load("steer_text"))
    second_text = max(i for i, o in enumerate(objects) if o.get("type") == "assistant")
    _parser, events = replay("steer_text", upto=second_text + 1, code=1)
    done = completions(events)
    assert done[-1].status is TurnStatus.FAILED
    first = results("steer_text")[0]["result"]
    assert done[-1].final_text.startswith(first + "\n\n# ")  # and the unfinished loop's text


def test_a_failed_further_loop_keeps_its_agent_text():
    """codex on #197: a second loop that wrote text and then failed (an interrupt, an API
    error) keeps that text after the first result's, as a failed single-result turn does."""
    objects = stdout(load("steer_text"))
    second_text = max(i for i, o in enumerate(objects) if o.get("type") == "assistant")
    sid = "11111111-2222-4333-8444-555555555555"
    parser = cs.StreamParser(sid, cb.new_turn_id(sid), multi_result=True)
    for obj in objects[: second_text + 1]:
        parser.feed(obj)
    failed = {
        "type": "result",
        "subtype": "error_during_execution",
        "is_error": True,
        "num_turns": 1,
        "result": "API Error: overloaded",
    }
    done = completions(parser.feed(failed) + parser.finish(0, ""))
    assert len(done) == 1 and done[0].status is TurnStatus.FAILED
    first = results("steer_text")[0]["result"]
    loop_text = next(
        b["text"] for b in objects[second_text]["message"]["content"] if b["type"] == "text"
    )
    assert done[0].final_text == first + "\n\n" + loop_text
    assert "overloaded" not in done[0].final_text and "overloaded" in done[0].error.message


# ------------------------------------------------------------------------------ StreamInput


class Writer:
    def __init__(self):
        self.lines: list[dict] = []
        self.closed = False

    def write(self, data: bytes) -> None:
        if self.closed:
            raise BrokenPipeError
        self.lines.append(json.loads(data))

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


def echo(uid: str) -> dict:
    return {"type": "user", "isReplay": True, "uuid": uid, "message": {"content": "x"}}


RESULT = {"type": "result", "subtype": "success", "num_turns": 1}
INIT = {"type": "system", "subtype": "init"}


async def test_stdin_closes_at_the_first_result_with_everything_taken_in():
    stream, writer = cb.StreamInput("go"), Writer()
    line = json.loads(stream.first_line())
    assert line["type"] == "user" and line["message"] == {"role": "user", "content": "go"}
    assert line["uuid"] == stream.prompt_uuid
    with pytest.raises(SteerRejected):  # before the prompt is written
        await stream.send("too early")
    stream.attach(writer)
    stream.observe(echo(stream.prompt_uuid))
    uid = await stream.send("also this")
    assert writer.lines[-1]["uuid"] == uid and writer.lines[-1]["message"]["content"] == "also this"
    stream.observe(echo(uid))
    stream.observe(RESULT)
    assert stream.closed and writer.closed and not stream.undelivered
    with pytest.raises(SteerRejected):
        await stream.send("after the end")


async def test_stdin_stays_open_for_a_steer_that_missed_the_result():
    stream, writer = cb.StreamInput("go"), Writer()
    stream.attach(writer)
    stream.observe(echo(stream.prompt_uuid))
    uid = await stream.send("late")
    stream.observe(RESULT)  # written, not taken in: a further loop follows
    assert stream.open
    stream.observe(INIT)
    await stream.send("later still")  # still accepted
    stream.observe({**RESULT, "user_message_uuids": [uid]})
    assert stream.open  # the second steer has not been taken in
    stream.observe(echo(stream.steers[-1]))
    stream.observe(RESULT)
    assert stream.closed


async def test_the_empty_preamble_result_does_not_close_stdin():
    stream, writer = cb.StreamInput("go"), Writer()
    stream.attach(writer)
    stream.observe({**RESULT, "num_turns": 0})  # before the prompt is taken in
    assert stream.open
    stream.observe(echo(stream.prompt_uuid))
    stream.observe(RESULT)
    assert stream.closed


async def test_stdin_closes_when_no_further_loop_comes():
    stream, writer = cb.StreamInput("go", idle_close_s=0.05), Writer()
    stream.attach(writer)
    stream.observe(echo(stream.prompt_uuid))
    await stream.send("never echoed")
    stream.observe(RESULT)
    assert stream.open
    await asyncio.sleep(0.2)
    assert stream.closed and writer.closed and len(stream.undelivered) == 1


async def test_a_further_loop_disarms_the_idle_close():
    stream, writer = cb.StreamInput("go", idle_close_s=0.05), Writer()
    stream.attach(writer)
    stream.observe(echo(stream.prompt_uuid))
    await stream.send("late")
    stream.observe(RESULT)
    stream.observe(INIT)
    await asyncio.sleep(0.2)
    assert stream.open


def tasks(*entries: tuple[str, str], **extra) -> dict:
    """A `background_tasks_changed`: every live background task, (id, type) (2.1.283's schema)."""
    listed = [{"task_id": i, "task_type": kind, "description": "d", **extra} for i, kind in entries]
    return {"type": "system", "subtype": "background_tasks_changed", "tasks": listed}


async def test_stdin_stays_open_while_a_background_subagent_runs():
    """#660: the CLI waits for a background sub-agent after the `result` of the loop that started
    it, and its notification starts a further loop; a message meanwhile gets a loop of its own.
    stdin used to close at that first `result`, so the message was held until the end."""
    stream, writer = cb.StreamInput("go", idle_close_s=0.05), Writer()
    stream.attach(writer)
    stream.observe(echo(stream.prompt_uuid))
    stream.observe(tasks(("a1", "local_agent")))
    stream.observe(RESULT)  # everything taken in, but the sub-agent runs on
    assert stream.open and stream.waited == {"a1"}
    await asyncio.sleep(0.2)  # the short idle close is not the sub-agent's
    assert stream.open
    uid = await stream.send("what's the status?")
    stream.observe(INIT)
    stream.observe(echo(uid))
    stream.observe(RESULT)  # the steer's own loop
    assert stream.open
    stream.observe(tasks())  # the sub-agent is done; its notification's loop follows
    stream.observe({"type": "system", "subtype": "task_notification", "task_id": "a1"})
    stream.observe(INIT)
    await asyncio.sleep(0.2)
    assert stream.open
    stream.observe(RESULT)
    assert stream.closed and writer.closed and not stream.undelivered


def owned(task_id: str) -> dict:
    """2.1.283's `task_started` for a command a sub-agent started (`subagent_background_quick`)."""
    return {
        "type": "system",
        "subtype": "task_started",
        "task_id": task_id,
        "owned_by_subagent": True,
        "task_type": "local_bash",
    }


async def test_a_background_command_keeps_stdin_open_until_its_notification():
    """#1065 (Drew, Dec 5: option 1): Claude Code 2.1.311 holds a `-p` run open while a
    background command of the main thread runs, then loops for its notification. stdin used to
    close at the answer's `result`, so a message meanwhile waited for the command to end. Now
    it stays open: the message gets a loop of its own, as with a sub-agent (#660)."""
    stream, writer = cb.StreamInput("go", idle_close_s=0.05), Writer()
    stream.attach(writer)
    stream.observe(echo(stream.prompt_uuid))
    stream.observe(tasks(("b1", "local_bash")))
    stream.observe({"type": "system", "subtype": "task_started", "task_id": "b1"})
    stream.observe(RESULT)  # the answer: `sleep 45` runs on
    await asyncio.sleep(0.2)  # the short idle close is not the command's
    assert stream.open and stream.waited == {"b1"}
    uid = await stream.send("what's the status?")
    stream.observe(INIT)
    stream.observe(echo(uid))
    stream.observe(RESULT)  # the message's own loop
    assert stream.open
    stream.observe(tasks())  # the command ended; its notification's loop follows
    stream.observe({"type": "system", "subtype": "task_notification", "task_id": "b1"})
    stream.observe(INIT)
    stream.observe(RESULT)
    assert stream.closed and writer.closed and not stream.undelivered


async def test_a_subagents_own_command_or_an_ambient_task_keeps_nothing_open():
    """The CLI waits only for its main thread's commands (2.1.332's print loop, a lead for the
    pin): a command a sub-agent started is stopped about 5 s after stdin closes, as 2.1.283's
    `subagent_background_quick` shows. 2.1.283 marks it in `task_started`, which comes just
    after the list that adds it; 2.1.332 gives it a `parent_task_id` in the list. An `ambient`
    task is no activity."""
    for listed in (
        [tasks(("b1", "local_bash")), owned("b1")],
        [tasks(("b1", "local_bash"), parent_task_id="a1")],
        [tasks(("a1", "local_agent"), ambient=True)],
    ):
        stream, writer = cb.StreamInput("go"), Writer()
        stream.attach(writer)
        stream.observe(echo(stream.prompt_uuid))
        for obj in listed:
            stream.observe(obj)
        stream.observe(RESULT)
        assert stream.closed, listed
    # a sub-agent's `task_started` (`parent_tool_use_id`) or one without the mark changes nothing
    tracked = cb.BackgroundTasks()
    tracked.observe(tasks(("b1", "local_bash"), ("b2", "local_bash")))
    assert not tracked.observe({**owned("b1"), "parent_tool_use_id": "tu1"})
    assert not tracked.observe({**owned("b2"), "owned_by_subagent": False})
    assert tracked.waited() == {"b1", "b2"} and tracked.stopped() == 0


async def test_a_malformed_task_entry_fails_nothing():
    """Codex round 1 on #1266: the parser reads the task list at each `result`, so an entry
    whose `task_type` is no string (a list, unhashable) must not turn a successful result into
    a failed turn, nor raise in `StreamInput`. Like an entry that is no object, it counts as a
    task the CLI stops."""
    sid = "11111111-2222-4333-8444-555555555555"
    parser = cs.StreamParser(sid, cb.new_turn_id(sid))
    bad = {"type": "system", "subtype": "background_tasks_changed", "tasks": [{"task_type": []}]}
    init = {"type": "system", "subtype": "init", "session_id": sid, "model": "m"}
    events = [e for obj in (init, bad, {**RESULT, "result": "ok"}) for e in parser.feed(obj)]
    (done,) = completions(events + parser.finish(0, ""))
    assert done.status is TurnStatus.COMPLETED
    assert done.final_text == "ok\n\n" + cs.BACKGROUND_NOTE
    stream = cb.StreamInput("go")
    stream.attach(Writer())
    stream.observe(echo(stream.prompt_uuid))
    stream.observe(bad)
    stream.observe(RESULT)
    assert stream.closed


STOPPED = {"type": "system", "subtype": "task_notification", "task_id": "b1", "status": "stopped"}


def test_a_command_stopped_after_the_last_result_gets_the_note():
    """Codex round 2 on #1266: a waited command the CLI stops after all, past the last
    `result` (at its ceiling; or 2.1.283 as stdin closes, with `steer = false`), is told of by
    its `task_notification`, `stopped` (`subagent_background_quick`), and by no further loop:
    `noted` adds the note to the completion kept. A loop after the stop, which tells the agent,
    takes it back; a sub-agent's notification is no stop of the turn's."""
    sid = "11111111-2222-4333-8444-555555555555"
    init = {"type": "system", "subtype": "init", "session_id": sid, "model": "m"}
    for multi in (False, True):
        parser = cs.StreamParser(sid, cb.new_turn_id(sid), multi_result=multi)
        stream = (init, tasks(("b1", "local_bash")), {**RESULT, "result": "Started it."})
        (done,) = completions([e for obj in stream for e in parser.feed(obj)])
        assert parser.noted(done) is done  # waited for: no note yet
        assert parser.feed({**STOPPED, "parent_tool_use_id": "tu1"}) == []
        assert parser.noted(done) is done
        parser.feed({**STOPPED, "status": "completed"})
        assert parser.noted(done) is done  # it ended by itself
        parser.feed(tasks())
        parser.feed(STOPPED)
        assert parser.noted(done).final_text == "Started it.\n\n" + cs.BACKGROUND_NOTE
        assert parser.noted(parser.noted(done)) == parser.noted(done)  # never twice
        # an answer that quotes the note still gets the bridge's own at its end (Codex on #1268)
        for quoted in (
            f"Last time you saw:\n> {cs.BACKGROUND_NOTE}\n\nStarted it again.",
            f"The previous warning read:\n\n> {cs.BACKGROUND_NOTE}",
        ):
            assert parser.noted(replace(done, final_text=quoted)).final_text == (
                quoted + "\n\n" + cs.BACKGROUND_NOTE
            )
        failed = TurnCompleted(session_id=sid, turn_id="t", status=TurnStatus.FAILED)
        assert parser.noted(failed) is failed
        parser.feed(init)
        (later,) = completions(parser.feed({**RESULT, "result": "It was stopped."}))
        assert parser.noted(later) is later


async def test_stdin_closes_when_the_subagent_outlives_its_wait():
    """A sub-agent that never ends, the model idle: stdin closes `subagent_idle_close_s` after
    the `result` (by default `SUBAGENT_IDLE_CLOSE_S`), and the CLI's own wait for it applies."""
    stream = cb.StreamInput("go", idle_close_s=0.05, subagent_idle_close_s=0.3)
    stream.attach(Writer())
    assert cb.StreamInput("x").subagent_idle_close_s == cb.SUBAGENT_IDLE_CLOSE_S == 600.0
    stream.observe(echo(stream.prompt_uuid))
    stream.observe(tasks(("a1", "local_agent")))
    stream.observe(RESULT)
    await asyncio.sleep(0.15)
    assert stream.open
    await asyncio.sleep(0.4)
    assert stream.closed and stream.waited == {"a1"}
    with pytest.raises(SteerRejected):
        await stream.send("held for the next turn")


async def test_a_running_command_keeps_stdin_open_past_a_subagents_wait():
    """#1065's live checks L3 and L3b: Claude Code 2.1.311 holds the turn for a background
    command until it ends or reaches its own time limit, and closing stdin 600 s after the last
    `result` left a later message waiting about 14.7 minutes for it. So while a command of the main
    thread runs, stdin stays open past `subagent_idle_close_s`, up to `command_idle_close_s`,
    a backstop for a CLI that never reports the command's end. Once the last command ends with
    a sub-agent still running, the sub-agent's wait applies from then."""
    stream = cb.StreamInput(
        "go", idle_close_s=5.0, subagent_idle_close_s=0.2, command_idle_close_s=0.6
    )
    stream.attach(Writer())
    assert cb.StreamInput("x").command_idle_close_s == cb.COMMAND_IDLE_CLOSE_S == 7800.0
    stream.observe(echo(stream.prompt_uuid))
    stream.observe(tasks(("b1", "local_bash")))
    stream.observe(RESULT)
    await asyncio.sleep(0.35)  # past the sub-agent's 0.2 s
    assert stream.open and stream.commands == {"b1"}
    await asyncio.sleep(0.4)  # past the backstop
    assert stream.closed
    # a command and a sub-agent: the command's end leaves the sub-agent's wait, from then
    stream = cb.StreamInput(
        "go", idle_close_s=5.0, subagent_idle_close_s=0.2, command_idle_close_s=60
    )
    stream.attach(Writer())
    stream.observe(echo(stream.prompt_uuid))
    stream.observe(tasks(("b1", "local_bash"), ("a1", "local_agent")))
    stream.observe(RESULT)
    await asyncio.sleep(0.3)
    assert stream.open
    stream.observe(tasks(("a1", "local_agent")))  # the command ended; the sub-agent runs on
    assert stream.open and not stream.commands and stream.waited == {"a1"}
    await asyncio.sleep(0.3)
    assert stream.closed
    # a sub-agent's own command is no reason to keep stdin open (2.1.311 marks it both ways)
    tracked = cb.BackgroundTasks()
    tracked.observe(tasks(("b1", "local_bash"), parent_task_id="a1"))
    assert not tracked.commands()


async def test_a_two_hour_command_keeps_stdin_open_to_its_limit():
    """#1065's rerun R4: the agent may give a background command a `timeout` of up to 2 hours,
    the CLI's stated maximum, and R4's raised it to 41 minutes unprompted. Such a command
    starts before its loop's `result`, so the CLI stops it within 2 hours of the last `result`:
    the backstop, armed at that `result`, lies past that, by a margin for the CLI's report."""
    stream = cb.StreamInput("go")
    stream.attach(Writer())
    stream.observe(echo(stream.prompt_uuid))
    call = {"type": "tool_use", "id": "tu1", "name": "Bash"}
    two_hours_ms = 2 * 3600 * 1000  # the Bash tool's stated maximum `timeout`
    call["input"] = {"command": "sleep 7000", "run_in_background": True, "timeout": two_hours_ms}
    stream.observe({"type": "assistant", "message": {"id": "m1", "content": [call]}})
    stream.observe(tasks(("b1", "local_bash")))
    stream.observe({"type": "system", "subtype": "task_started", "task_id": "b1"})
    stream.observe(RESULT)
    left = stream._timer.when() - asyncio.get_running_loop().time()
    assert stream.open and 7200 + 300 < left <= cb.COMMAND_IDLE_CLOSE_S
    stream.close()


async def test_task_list_updates_never_lengthen_the_subagents_wait():
    """Codex on #814: the wait runs from the last `result`. Updates about other tasks (a
    background command of the sub-agent's, an ambient watcher) used to restart it each time, so
    a stuck sub-agent could hold stdin open for ever, and the CLI's own wait never began. The
    last sub-agent's end shortens it to `idle_close_s`, and never lengthens it either."""
    stream = cb.StreamInput("go", idle_close_s=5.0, subagent_idle_close_s=1.0)
    stream.attach(Writer())
    stream.observe(echo(stream.prompt_uuid))
    stream.observe(tasks(("a1", "local_agent")))
    stream.observe(RESULT)
    for listed in (("b1", "local_bash"), ("m1", "monitor"), ("b2", "local_bash")):
        await asyncio.sleep(0.3)  # at 0.3, 0.6 and 0.9 s, before the 1 s deadline
        stream.observe(tasks(("a1", "local_agent"), listed))
    assert stream.open
    await asyncio.sleep(0.4)  # 1.3 s after the `result`
    assert stream.closed  # restarted at 0.9 s, it would close at 1.9 s
    # the sub-agent's end 0.2 s before a 0.5 s deadline: no new 5 s wait
    stream = cb.StreamInput("go", idle_close_s=5.0, subagent_idle_close_s=0.5)
    stream.attach(Writer())
    stream.observe(echo(stream.prompt_uuid))
    stream.observe(tasks(("a1", "local_agent")))
    stream.observe(RESULT)
    await asyncio.sleep(0.3)
    stream.observe(tasks())
    await asyncio.sleep(0.5)
    assert stream.closed


async def test_stdin_closes_when_no_loop_follows_the_subagents_end():
    """A sub-agent gone after the `result` (stopped, say) with no notification's loop after it:
    stdin closes `idle_close_s` later, as for a line no loop takes in."""
    stream = cb.StreamInput("go", idle_close_s=0.05, subagent_idle_close_s=60)
    stream.attach(Writer())
    stream.observe(echo(stream.prompt_uuid))
    stream.observe(tasks(("a1", "local_agent")))
    stream.observe(RESULT)
    stream.observe(tasks())
    assert stream.open
    await asyncio.sleep(0.2)
    assert stream.closed


def test_a_running_subagent_or_command_adds_no_background_note():
    """The note that `-p` stopped a background job at the turn's end (#36) is not about a
    sub-agent or a main-thread command, which the CLI waits for: the turn's last `result` comes
    after it (#660, #1065). A sub-agent's own command is stopped, and gets the note."""
    sid = "11111111-2222-4333-8444-555555555555"
    parser = cs.StreamParser(sid, cb.new_turn_id(sid), multi_result=True)
    text = {
        "type": "assistant",
        "message": {"id": "m1", "content": [{"type": "text", "text": "ok"}]},
    }
    stream = [
        {"type": "system", "subtype": "init", "session_id": sid, "model": "m"},
        tasks(("a1", "local_agent")),
        text,
        {**RESULT, "result": "Started it."},
    ]
    (done,) = completions([e for obj in stream for e in parser.feed(obj)])
    assert done.final_text == "Started it."
    parser.feed(tasks(("a1", "local_agent"), ("b1", "local_bash")))
    (done,) = completions(parser.feed({**RESULT, "result": "And a command."}))
    assert cs.BACKGROUND_NOTE not in done.final_text  # the main thread's: waited for
    parser.feed(owned("b1"))
    (done,) = completions(parser.feed({**RESULT, "result": "The sub-agent's, then."}))
    assert done.final_text.endswith(cs.BACKGROUND_NOTE)  # stopped, as before


# ------------------------------------------------------------------- the backend, end to end


def integration(test):
    test = pytest.mark.skipif(sys.platform == "win32", reason="fake binary needs a shebang")(test)
    return pytest.mark.integration(test)


async def started(home, fixture, monkeypatch, *, steer=True, text="go"):
    path = fixture if isinstance(fixture, pathlib.Path) else recording(fixture)
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_FIXTURE", str(path))
    backend = make_backend(home, steer=steer)
    await backend.start()
    await backend._events.get()
    sid = (await backend.create_session(SessionSpec(cwd=str(home["work"]), name="t"))).native_id
    tid = await backend.start_turn(sid, UserInput(text=text, client_id="c1"))
    return backend, sid, tid


async def steer_when_ready(backend, sid, tid, text):
    """The core steers whenever a message arrives; here, as soon as the prompt is written."""
    async with asyncio.timeout(10):
        while True:
            stream = backend._sessions[sid].stdin
            if stream is not None and stream.open:
                return await backend.steer(sid, tid, UserInput(text=text, client_id="c2"))
            await asyncio.sleep(0.01)


@integration
async def test_flag_off_runs_the_turn_exactly_as_before(home, monkeypatch):
    backend, sid, tid = await started(home, "simple", monkeypatch, steer=False, text="ping?")
    assert not backend.capabilities.steer
    with pytest.raises(SteerRejected, match="cannot take input"):
        await backend.steer(sid, tid, UserInput(text="x", client_id="c2"))
    await drain(backend)
    call = calls(home)[0]
    assert "--input-format" not in call["argv"] and "--replay-user-messages" not in call["argv"]
    assert call["stdin"] == "ping?" and "stdin_line" not in call
    assert backend._sessions[sid].stdin is None
    await backend.close()


@integration
async def test_a_steer_during_a_tool_call_reaches_the_turn(home, monkeypatch):
    backend, sid, tid = await started(home, "steer_tool", monkeypatch, text="sleep 20")
    assert backend.capabilities.steer
    async for ev in backend.events():  # the core steers when a message arrives mid-turn
        if isinstance(ev, ItemStarted):
            break
    await backend.steer(sid, tid, UserInput(text="also echo steered", client_id="c2"))
    events = await drain(backend, extra=1)
    done = completions(events)
    assert len(done) == 1 and done[0].status is TurnStatus.COMPLETED
    assert "steered" in done[0].final_text
    log = [json.loads(line) for line in home["log"].read_text().splitlines()]
    call = log[0]
    i = call["argv"].index("--input-format")
    assert call["argv"][i + 1] == "stream-json" and "--replay-user-messages" in call["argv"]
    assert call["stdin_line"]["message"] == {"role": "user", "content": "sleep 20"}
    steers = [entry["steer"] for entry in log if "steer" in entry]
    assert [s["message"]["content"] for s in steers] == ["also echo steered"]
    assert backend._sessions[sid].stdin is None  # gone with the turn
    with pytest.raises(SteerRejected):
        await backend.steer(sid, tid, UserInput(text="late", client_id="c3"))
    await backend.close()


@integration
async def test_the_backend_reports_the_steer_claude_took_in(home, monkeypatch):
    """#654: `steer()` keeps the input's client_id with the line's uuid, and the CLI's echo of
    that uuid comes out as the steer's `ItemCompleted(USER_MESSAGE)`, after the tool call."""
    backend, sid, tid = await started(home, "steer_tool", monkeypatch, text="sleep 20")
    async for ev in backend.events():
        if isinstance(ev, ItemStarted):
            break
    await backend.steer(sid, tid, UserInput(text="also echo steered", client_id="c2"))
    events = await drain(backend, extra=1)
    (echo,) = steer_echoes(events)
    assert (echo.session_id, echo.turn_id, echo.item.client_id) == (sid, tid, "c2")
    ended = next(
        e for e in events if isinstance(e, ItemCompleted) and e.item.kind is ItemKind.COMMAND
    )
    assert events.index(ended) < events.index(echo) < events.index(completions(events)[0])
    await backend.close()


@integration
async def test_a_steer_while_the_answer_is_written_adds_a_second_answer(home, monkeypatch):
    backend, sid, tid = await started(home, "steer_text", monkeypatch)
    await steer_when_ready(backend, sid, tid, "Also add a one-line title at the top.")
    done = completions(await drain(backend, extra=1))
    texts = [r["result"] for r in results("steer_text")]
    assert len(done) == 1 and done[0].final_text == texts[0] + "\n\n" + texts[1]
    await backend.close()


@integration
async def test_stdin_closes_at_the_result_and_a_later_steer_is_held(home, monkeypatch):
    """(c): the backend closes stdin at the first result (everything taken in), so the fake,
    waiting where the recording wrote its steer, sees EOF and exits like the real CLI; a steer
    from then on is rejected and the core holds it for the next turn."""
    backend, sid, tid = await started(home, "steer_after_result", monkeypatch)
    done = completions(await drain(backend, extra=1))
    assert len(done) == 1 and done[0].final_text == "pong"
    assert not [entry for entry in calls(home) if "steer" in entry]
    with pytest.raises(SteerRejected):
        await backend.steer(sid, tid, UserInput(text="ping", client_id="c2"))
    await backend.close()


@integration
async def test_a_steered_resume_after_a_stopped_task_answers(home, monkeypatch):
    backend, sid, tid = await started(home, "steer_resume", monkeypatch, text="Summarise.")
    await steer_when_ready(backend, sid, tid, "Also echo steered.")
    done = completions(await drain(backend, extra=1))
    assert len(done) == 1 and done[0].status is TurnStatus.COMPLETED
    assert done[0].final_text == results("steer_resume")[-1]["result"]
    await backend.close()


@integration
async def test_a_steer_that_never_reaches_claude_is_reported(home, monkeypatch):
    """A steer written before a result but never taken in: stdin closes after the idle wait
    and the answer says the message did not arrive (the core had already cleared it)."""
    monkeypatch.setattr(cb, "STEER_IDLE_CLOSE_S", 0.2)
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_REALTIME", "1")  # the steer lands before the result
    backend, sid, tid = await started(home, "simple", monkeypatch)
    await steer_when_ready(backend, sid, tid, "and another thing")
    done = completions(await asyncio.wait_for(drain(backend, extra=1), 30))
    assert done[0].status is TurnStatus.COMPLETED
    assert done[0].final_text.startswith("pong")
    assert done[0].final_text.endswith(
        "\n\n⚠️ **Bridge** (not Claude): A message sent during this turn did not reach Claude; "
        "send it again."
    )
    await backend.close()


@integration
async def test_a_stop_with_stdin_open_does_not_hang(home, monkeypatch):
    """Item 4: a stop closes stdin first, then the §9.6 group signals."""
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_HANG", "1")
    backend, sid, tid = await started(home, "steer_tool", monkeypatch)
    await steer_when_ready(backend, sid, tid, "also this")
    await backend.interrupt(sid)
    with pytest.raises(SteerRejected):
        await backend.steer(sid, tid, UserInput(text="after the stop", client_id="c3"))
    done = completions(await asyncio.wait_for(drain(backend, extra=1), 30))
    assert done[0].status is TurnStatus.INTERRUPTED
    await backend.close()


@integration
async def test_a_steer_before_the_prompt_is_written_is_held(home, monkeypatch):
    """Before the process has the prompt there is nothing to steer: `SteerRejected`, and the
    core holds the message (§7.3). A wrong turn id is rejected too."""
    backend, sid, tid = await started(home, "steer_text", monkeypatch)
    with pytest.raises(SteerRejected):
        await backend.steer(sid, tid, UserInput(text="too early", client_id="c2"))
    first = await asyncio.wait_for(backend._events.get(), 5)
    assert isinstance(first, TurnStarted)
    await steer_when_ready(backend, sid, tid, "Also add a one-line title at the top.")
    with pytest.raises(SteerRejected):
        await backend.steer(sid, "another-turn", UserInput(text="x", client_id="c3"))
    await drain(backend, extra=1)
    await backend.close()


# ---------------------------------------------------- a background sub-agent (#660), end to end

STARTED = "I started a sub-agent in the background."
STATUS = "Status: the sub-agent is still running."
FINISHED = "The sub-agent finished; it replied: done."
SUBAGENT_STEP = {"type": "assistant", "message": {"content": []}}  # the sub-agent's own message


def subagent_fixture(
    path: pathlib.Path, *, steer: bool = False, never_ends: bool = False, command: bool = False
):
    """A turn whose background sub-agent outlives its first `result`, in 2.1.283's shapes (the
    2026-10-25 rows of DECISIONS and the CLI's schemas), written here so that a test can vary it:
    `subagent_background` is the recording, with a steer. With `steer`, the fake waits after that
    `result` for a line, which gets a loop of its own; `never_ends` stops the replay there for a
    signal. Otherwise the sub-agent ends, and its notification starts the last loop. With
    `command`, a background command of the main thread takes the sub-agent's place, which Claude
    Code 2.1.311 holds the run open for and then loops for (#1065)."""
    agent = {"task_id": "a1", "task_type": "local_agent", "description": "sleep, then done"}
    call = {
        "type": "tool_use",
        "id": "tu1",
        "name": "Agent",
        "input": {"description": "sleep, then done", "prompt": "…", "run_in_background": True},
    }
    launched = {
        "type": "tool_result",
        "tool_use_id": "tu1",
        "content": "Async agent launched successfully. You will be notified when it completes.",
    }
    if command:
        agent = {"task_id": "b1", "task_type": "local_bash", "description": "sleep 45"}
        call = {**call, "name": "Bash", "input": {"command": "sleep 45", "run_in_background": True}}
        launched = {**launched, "content": "Command running in background with ID: b1."}
    ended = {"type": "system", "subtype": "task_notification", "status": "completed", **agent}

    def out(t, data, **extra):
        return {"kind": "stdout", "t": t, "data": {"session_id": "", **data}, **extra}

    def result(t, text, num_turns, uid, **extra):
        data = {**RESULT, "num_turns": num_turns, "result": text, "user_message_uuids": [uid]}
        return out(t, {**data, "usage": {"input_tokens": 1, "output_tokens": 1}}, **extra)

    def said(t, mid, text, **extra):
        message = {"id": mid, "content": [{"type": "text", "text": text}]}
        return out(
            t, {"type": "assistant", "message": message, "parent_tool_use_id": None}, **extra
        )

    records = [
        {"kind": "meta", "fixture": 1, "version": "2.1.283", "scenario": "subagent (synthetic)"},
        {"kind": "stdin", "t": 0.0, "uuid": "p", "text": "go"},
        out(0.5, INIT),
        out(1.0, {**echo("p"), "parent_tool_use_id": None}),
        out(2.0, {"type": "assistant", "message": {"id": "m1", "content": [call]}}),
        out(2.1, tasks((agent["task_id"], agent["task_type"]))),
        out(2.1, {"type": "system", "subtype": "task_started", "tool_use_id": "tu1", **agent}),
        out(2.2, {"type": "user", "message": {"content": [launched]}}),
        *([] if command else [out(2.5, {**SUBAGENT_STEP, "parent_tool_use_id": "tu1"})]),
        said(3.0, "m2", STARTED),
        result(3.9, STARTED, 2, "p"),
    ]
    if steer:
        records += [
            {"kind": "stdin", "t": 30.0, "uuid": "s", "text": "status?", "optional": True},
            out(30.1, INIT, **{"for": "s"}),
            out(30.2, {**echo("s"), "parent_tool_use_id": None}, **{"for": "s"}),
            said(31.0, "m3", STATUS, **{"for": "s"}),
            result(31.1, STATUS, 1, "s", **{"for": "s"}),
        ]
    if never_ends:
        records.append({"kind": "hang"})
    records += [
        out(97.0, tasks()),
        out(97.0, ended),
        out(97.1, INIT),
        out(97.2, {"type": "user", "message": {"role": "user", "content": "<task-notification>"}}),
        said(98.1, "m4", FINISHED),
        result(98.2, FINISHED, 1, "p"),
        {"kind": "exit", "t": 98.2, "code": 0},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    return path


async def after_first_result(backend, sid):
    """Once the backend has read the first `result`: stdin kept open after it, or closed there
    (as it was before #660, whose `StreamInput` has no `_after_result`)."""
    async with asyncio.timeout(10):
        while True:
            stream = backend._sessions[sid].stdin
            if stream is not None and (stream.closed or getattr(stream, "_after_result", False)):
                return stream
            await asyncio.sleep(0.01)


@integration
@pytest.mark.parametrize("task", ["recorded", "sub-agent", "command"])
async def test_a_steer_while_a_background_task_runs_gets_its_own_loop(
    home, monkeypatch, tmp_path, task
):
    """#660, case 1: the parent ended its loop while its sub-agent runs. stdin used to close at
    that first `result`, so the message was refused and held (⏳) until the sub-agent was done.
    Now it is written, taken in by a loop of its own, and answered before the sub-agent's end.
    #1065: the same for a background command of the main thread's, which 2.1.311 waits for,
    with no note that a background job was stopped. `recorded`: 2.1.311's `subagent_background`,
    whose steer comes 3 s after the first `result` and is answered a minute before the
    sub-agent ends."""
    texts = (STARTED, STATUS, FINISHED)
    if task == "recorded":
        fixture = recording("subagent_background")
        texts = tuple(r["result"] for r in results("subagent_background"))
        assert len(texts) == 3
    else:
        fixture = subagent_fixture(
            tmp_path / "subagent.jsonl", steer=True, command=task == "command"
        )
    backend, sid, tid = await started(home, fixture, monkeypatch)
    stream = await after_first_result(backend, sid)
    assert stream.open
    await backend.steer(sid, tid, UserInput(text="what's the status?", client_id="c2"))
    events = await asyncio.wait_for(drain(backend, extra=1), 30)
    (done,) = completions(events)
    assert done.status is TurnStatus.COMPLETED
    assert done.final_text == "\n\n".join(texts)
    (taken,) = steer_echoes(events)
    assert taken.item.client_id == "c2"
    steers = [entry["steer"] for entry in calls(home) if "steer" in entry]
    assert [s["message"]["content"] for s in steers] == ["what's the status?"]
    assert backend._sessions[sid].stdin is None
    await backend.close()


@pytest.mark.parametrize("version", ["2.1.283", "2.1.311"])
async def test_the_quick_subagent_recording_keeps_stdin_open_until_its_last_loop(version):
    """`subagent_background_quick`, recorded live with 2.1.283 and #660's `StreamInput`, and
    again with 2.1.311 (#1065's live check L5): the CLI lists the `local_agent` before the first
    `result`; it leaves the list, and sends its `task_notification` (2.1.283 after the list,
    2.1.311 before it); and its notification starts a further loop by itself, stdin open (the
    assumption of DECISIONS' 2026-11-05 row, now seen). stdin closes at that loop's `result`,
    though the sub-agent's own background `local_bash` still runs: `-p` stops it."""
    objects = stdout(load("subagent_background_quick", version))
    kinds = [(o.get("type"), o.get("subtype")) for o in objects]
    first, last = [i for i, k in enumerate(kinds) if k[0] == "result"]
    listings = [
        (i, {task["task_type"] for task in o["tasks"]})
        for i, o in enumerate(objects)
        if o.get("subtype") == "background_tasks_changed"
    ]
    assert any(i < first and "local_agent" in types for i, types in listings)
    gone = next(i for i, types in listings if i > first and "local_agent" not in types)
    notified = next(i for i, k in enumerate(kinds) if k == ("system", "task_notification"))
    loop = next(i for i, k in enumerate(kinds) if i > first and k == ("system", "init"))
    assert first < gone < loop < last and first < notified < loop
    prompt = load("subagent_background_quick", version)[1]  # the `stdin` record of the prompt
    stream, writer = cb.StreamInput(prompt["text"]), Writer()
    stream.pending = {prompt["uuid"]}  # the recorded uuid, which the CLI echoes
    stream.attach(writer)
    seen = []
    for i, obj in enumerate(objects):
        stream.observe(obj)
        if i in (first, loop, last):
            seen.append(stream.open)
    assert seen == [True, True, False] and writer.closed
    assert "local_bash" in [types for i, types in listings if i < last][-1]  # still running


@integration
@pytest.mark.parametrize("version", ["2.1.283", "2.1.311"])
async def test_the_quick_subagent_recording_end_to_end(home, monkeypatch, version):
    """The recording replayed through the backend: both results, in order, and the note that
    a background job (the sub-agent's own `local_bash`, stopped 5 s after stdin closed) was
    stopped. 2.1.311 marks that command both ways, `owned_by_subagent` and `parent_task_id`."""
    path = recording("subagent_background_quick", version)
    backend, _sid, _tid = await started(home, path, monkeypatch)
    (done,) = completions(await asyncio.wait_for(drain(backend, extra=1), 30))
    texts = [r["result"] for r in results("subagent_background_quick", version)]
    assert done.status is TurnStatus.COMPLETED
    assert done.final_text == "\n\n".join([*texts, cs.BACKGROUND_NOTE])
    await backend.close()


@integration
@pytest.mark.parametrize("fixture", ["recording", "command"])
async def test_with_steering_off_every_result_is_in_the_completion(
    home, monkeypatch, tmp_path, fixture
):
    """#1271: with `steer = false` a turn that a background task keeps going still ends in
    several `result`s, its notification's loop ending in one of its own: the 2.1.311 recording
    of a sub-agent, and a main-thread command (#1065). The backend sent one `TurnCompleted` per
    `result`, and the core took the first, dropping the later answers. Now it sends one, once
    the process is gone, with every `result`'s text in order, as with steering on; its usage is
    the process's, not each result's added up (`modelUsage` adds up over the process)."""
    if fixture == "recording":
        path = recording("subagent_background_quick", "2.1.311")
        texts = [r["result"] for r in results("subagent_background_quick", "2.1.311")]
        texts.append(cs.BACKGROUND_NOTE)  # the sub-agent's own command, stopped at the end
    else:
        path, texts = (
            subagent_fixture(tmp_path / "command.jsonl", command=True),
            [STARTED, FINISHED],
        )
    backend, sid, _tid = await started(home, path, monkeypatch, steer=False)
    events = await asyncio.wait_for(drain(backend, extra=1), 30)
    (done,) = completions(events)
    assert done.status is TurnStatus.COMPLETED
    assert done.final_text == "\n\n".join(texts)
    assert backend._events.empty()  # no second completion behind it
    assert "--input-format" not in calls(home)[0]["argv"]
    if fixture == "recording":
        cost = results("subagent_background_quick", "2.1.311")[-1]["total_cost_usd"]
        assert backend._sessions[sid].usage_total.cost_usd == pytest.approx(cost)
    await backend.close()


@integration
async def test_with_steering_off_a_stop_in_a_later_loop_keeps_every_answer(
    home, monkeypatch, tmp_path
):
    """#1271's review, N3: with steering off, `!stop` during the loop that a background task's
    notification started, after its answer and before its `result`. The turn is `INTERRUPTED`
    (⏹), with every answer so far, the cut loop's included (SPEC §9.6, §9.7); it used to
    complete with the first answer alone."""
    records = load("subagent_background_quick", "2.1.311")
    last = max(i for i, r in enumerate(records) if (r.get("data") or {}).get("type") == "result")
    path = tmp_path / "cut.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in [*records[:last], {"kind": "hang"}]))
    texts = [r["result"] for r in results("subagent_background_quick", "2.1.311")]
    backend, sid, _tid = await started(home, path, monkeypatch, steer=False)
    async with asyncio.timeout(10):
        async for ev in backend.events():  # the later loop's answer
            if isinstance(ev, ItemCompleted) and ev.item.text == texts[1]:
                break
    await backend.interrupt(sid)
    (done,) = completions(await asyncio.wait_for(drain(backend, extra=1), 30))
    assert done.status is TurnStatus.INTERRUPTED and done.error is None
    assert done.final_text == "\n\n".join(texts)
    await backend.close()


@integration
def test_claude_turn_shows_one_completion_with_every_result(tmp_path, monkeypatch, capsys):
    """Codex on #1304: `zab dev claude-turn` parses as the backend does, each completion with
    every `result` so far, so it shows the last one alone, once the turn is over: `--json` gets
    one `TurnCompleted`, as the core does, not one per `result` repeating the earlier ones."""
    from zab.dev import claude_turn

    path = recording("subagent_background_quick", "2.1.311")
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_FIXTURE", str(path))
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_NO_TRANSCRIPT", "1")
    argv = ["go", "--config-dir", str(tmp_path), "--binary", str(FAKE), "--cwd", str(tmp_path)]
    assert claude_turn.main([*argv, "--json"]) == 0
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    done = [e for e in events if e["event"] == "TurnCompleted"]
    texts = [r["result"] for r in results("subagent_background_quick", "2.1.311")]
    assert len(done) == 1 and events[-1] == done[0]
    assert done[0]["final_text"] == "\n\n".join([*texts, cs.BACKGROUND_NOTE])
    # round 2: the second loop cut before its `result`; the text shown is the failed
    # completion's, the first answer and the cut loop's, not the first answer's alone
    records = load("subagent_background_quick", "2.1.311")
    last = max(i for i, r in enumerate(records) if (r.get("data") or {}).get("type") == "result")
    cut = tmp_path / "cut.jsonl"
    cut.write_text(
        "".join(json.dumps(r) + "\n" for r in [*records[:last], {"kind": "exit", "code": 1}])
    )
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_FIXTURE", str(cut))
    assert claude_turn.main(argv) == 1
    shown = capsys.readouterr().out
    assert shown.rstrip().endswith(texts[1]) and texts[0] in shown.split("❌ Failed")[1]


@integration
async def test_a_background_subagent_turn_ends_after_its_notification(home, monkeypatch, tmp_path):
    """No message meanwhile: stdin closes at the `result` of the sub-agent's notification loop,
    and the turn posts both results, without the note of a stopped background job."""
    fixture = subagent_fixture(tmp_path / "subagent.jsonl")
    backend, _sid, _tid = await started(home, fixture, monkeypatch)
    (done,) = completions(await asyncio.wait_for(drain(backend, extra=1), 30))
    assert done.status is TurnStatus.COMPLETED
    assert done.final_text == STARTED + "\n\n" + FINISHED
    await backend.close()


@integration
@pytest.mark.parametrize("steer", [False, True])
async def test_a_command_the_cli_stops_after_the_answer_gets_the_note(
    home, monkeypatch, tmp_path, steer
):
    """Codex round 2 on #1266: the CLI stops a background command after the turn's last
    `result`, and no loop follows: 2.1.283 with `steer = false`, as stdin is closed from the
    start, or the CLI's ceiling with steering on. The answer says that a background job was
    stopped, as it did before #1065 made the command a waited task."""
    monkeypatch.setattr(cb, "STEER_IDLE_CLOSE_S", 0.2)  # the close once the command is gone
    path = stopped_fixture(tmp_path / "command.jsonl")
    backend, _sid, _tid = await started(home, path, monkeypatch, steer=steer)
    (done,) = completions(await asyncio.wait_for(drain(backend, extra=1), 30))
    assert done.status is TurnStatus.COMPLETED
    assert done.final_text == STARTED + "\n\n" + cs.BACKGROUND_NOTE
    await backend.close()


def stopped_fixture(path: pathlib.Path) -> pathlib.Path:
    """The background command's turn up to its answer's `result`, then the CLI stops the
    command (`subagent_background_quick`'s shapes) and exits, with no loop after."""
    lines = subagent_fixture(path, command=True).read_text().splitlines()
    records = [json.loads(line) for line in lines]
    first = next(i for i, r in enumerate(records) if (r.get("data") or {}).get("type") == "result")
    stop = [
        {"kind": "stdout", "t": 9.0, "data": {"session_id": "", **tasks()}},
        {"kind": "stdout", "t": 9.0, "data": {"session_id": "", **STOPPED}},
        {"kind": "exit", "t": 9.0, "code": 0},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in [*records[: first + 1], *stop]))
    return path


@integration
async def test_every_caller_of_run_parsed_turn_gets_the_late_note(tmp_path):
    """Codex round 3 on #1266: `zab dev claude-turn` and the jobs probe call `run_parsed_turn`,
    not the backend. Its last completion, delivered once the process has gone, and the
    `TurnInfo` it returns carry the note too."""
    sid = "11111111-2222-4333-8444-555555555555"
    config = cb.ClaudeConfig(binary=str(FAKE))
    argv = cb.build_argv(config, SessionSettings(), session_id=sid, resume=False)
    env = cb.turn_env(str(tmp_path / "account"), {"PATH": os.environ["PATH"]})
    env["ZAB_FAKE_CLAUDE_FIXTURE"] = str(stopped_fixture(tmp_path / "command.jsonl"))
    env["ZAB_FAKE_CLAUDE_NO_TRANSCRIPT"] = "1"
    parser = cs.StreamParser(sid, cb.new_turn_id(sid))
    events: list = []
    info, code = await cs.run_parsed_turn(
        argv, env=env, cwd=str(tmp_path), prompt="go", parser=parser, on_event=events.append
    )
    (done,) = completions(events)
    assert code == 0 and events[-1] is done
    assert done.final_text == info.final_text == STARTED + "\n\n" + cs.BACKGROUND_NOTE
    # round 4: a completion that a further loop follows comes before that loop's events
    env["ZAB_FAKE_CLAUDE_FIXTURE"] = str(subagent_fixture(tmp_path / "two.jsonl", command=True))
    parser = cs.StreamParser(sid, cb.new_turn_id(sid), multi_result=True)
    events = []
    await cs.run_parsed_turn(
        argv, env=env, cwd=str(tmp_path), prompt="go", parser=parser, on_event=events.append
    )
    ends = [i for i, e in enumerate(events) if isinstance(e, TurnCompleted)]
    later = [i for i, e in enumerate(events) if isinstance(e, TurnStarted)][-1]  # loop 2's init
    assert ends[0] < later < ends[1] == len(events) - 1
    last = events[-1]
    assert last.final_text == STARTED + "\n\n" + FINISHED  # it ended by itself: no note


@integration
async def test_a_stop_while_a_subagent_never_ends_interrupts_the_turn(home, monkeypatch, tmp_path):
    """A sub-agent that never ends: `!stop` closes stdin and signals the turn's process group,
    which holds the sub-agent too (DECISIONS, 2026-10-26), and the turn is `INTERRUPTED`, not
    completed with the first `result`'s text and a note that a background job was stopped."""
    fixture = subagent_fixture(tmp_path / "subagent.jsonl", never_ends=True)
    backend, sid, tid = await started(home, fixture, monkeypatch)
    await after_first_result(backend, sid)
    turn = backend._sessions[sid].turn
    await backend.interrupt(sid)
    with pytest.raises(SteerRejected):
        await backend.steer(sid, tid, UserInput(text="after the stop", client_id="c3"))
    (done,) = completions(await asyncio.wait_for(drain(backend, extra=1), 30))
    assert done.status is TurnStatus.INTERRUPTED
    assert done.final_text == STARTED
    assert not turn.group_alive()
    await backend.close()


@integration
async def test_a_stop_during_a_background_command_adds_no_note(home, monkeypatch, tmp_path):
    """#1065's live check L7 (the review's N2): under `!stop`, Claude Code 2.1.311 reports its
    background command `stopped` before it exits, which the parser takes for a late stop. The
    turn is `INTERRUPTED`, and its text is the answer alone: the stop stopped the command, as
    the status says, so the note that a background job was stopped isn't added."""
    path = subagent_fixture(tmp_path / "command.jsonl", command=True, never_ends=True)
    records = [json.loads(line) for line in path.read_text().splitlines()]
    hang = next(r for r in records if r.get("kind") == "hang")
    hang["on_signal"] = [{**STOPPED, "session_id": ""}, {**tasks(), "session_id": ""}]
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    backend, sid, _tid = await started(home, path, monkeypatch)
    await after_first_result(backend, sid)
    await backend.interrupt(sid)
    (done,) = completions(await asyncio.wait_for(drain(backend, extra=1), 30))
    assert done.status is TurnStatus.INTERRUPTED
    assert done.final_text == STARTED
    # the helper, on both paths to INTERRUPTED: the completion as it comes, and one kept
    noted = TurnCompleted(
        session_id=sid,
        turn_id="t",
        status=TurnStatus.COMPLETED,
        final_text=f"{STARTED}\n\n{cs.BACKGROUND_NOTE}",
    )
    assert cb._stopped_after_result(noted).final_text == STARTED
    quoted = replace(noted, final_text=f"> {cs.BACKGROUND_NOTE}\n\nMore.")
    assert cb._stopped_after_result(quoted).final_text == quoted.final_text
    # an answer that ends by quoting it keeps it: only a paragraph of its own is the note
    ending = replace(noted, final_text=f"The previous warning read:\n\n> {cs.BACKGROUND_NOTE}")
    assert cb._stopped_after_result(ending).final_text == ending.final_text
    alone = replace(noted, final_text=cs.BACKGROUND_NOTE)
    assert cb._stopped_after_result(alone).final_text == ""
    # the one rule, shared with the parser's (`ends_with_note`)
    assert cs.ends_with_note(noted.final_text) and cs.ends_with_note(cs.BACKGROUND_NOTE + "\n")
    assert not cs.ends_with_note(ending.final_text) and not cs.ends_with_note(None)
    assert cs.without_note(ending.final_text) == ending.final_text and cs.without_note(None) is None
    await backend.close()


@integration
async def test_stdin_closes_after_the_subagent_wait_and_the_cli_goes_on(
    home, monkeypatch, tmp_path
):
    """The sub-agent's wait with the model idle ends (`SUBAGENT_IDLE_CLOSE_S`, shortened here):
    stdin closes, a later message is held for the next turn, and the CLI still runs the
    sub-agent's notification loop and its `result` (the fake skips the line it never got)."""
    monkeypatch.setattr(cb, "SUBAGENT_IDLE_CLOSE_S", 0.3)
    fixture = subagent_fixture(tmp_path / "subagent.jsonl", steer=True)
    backend, sid, tid = await started(home, fixture, monkeypatch)
    stream = await after_first_result(backend, sid)
    assert stream.open
    await asyncio.sleep(1.0)  # past the wait: closed by its timer
    assert stream.closed
    with pytest.raises(SteerRejected):
        await backend.steer(sid, tid, UserInput(text="too late", client_id="c2"))
    (done,) = completions(await asyncio.wait_for(drain(backend, extra=1), 30))
    assert done.status is TurnStatus.COMPLETED
    assert done.final_text == STARTED + "\n\n" + FINISHED
    assert not [entry for entry in calls(home) if "steer" in entry]
    await backend.close()
