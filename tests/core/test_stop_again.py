"""A `!stop`, or a 🛑 on the turn's status message, after a stop that wasn't confirmed in 30 s
(#1805, SPEC §7.7): that turn may still run, and is asked again; no other turn is. The real
`Runtime` on the fake Zulip, with `FakeAppServer` or the fake Claude CLI."""

from __future__ import annotations

import pytest
from test_answer_kept import ANSWER, ends, running, state, told
from test_fork import OWNER
from test_fork import restarts as restarts
from test_lazy_reopen import recovered, until_true
from test_stop_undelivered import both, its_actor, stop

from zab.backends import codex
from zab.core.commands import NO_TURN_NOR_SUBAGENT, STOPPED_AGAIN, TURN_ELSEWHERE
from zab.core.session import StopTimeout

pytestmark = pytest.mark.integration


async def unconfirmed(rig, monkeypatch) -> str:
    """The topic's turn runs, 30 s after a `!stop` that Codex hasn't confirmed: its ID. From here
    on an interrupt is answered, and the turn runs on."""
    sid = await running(rig)
    actor = its_actor(rig)
    tid = actor.turn["native_turn_id"]
    actor.put(StopTimeout(tid))
    await actor.inbox.join()
    assert actor.turn is None and actor.unconfirmed_turn and state(rig) == "error"

    async def ignored(params):
        return {}, []

    monkeypatch.setattr(rig.server, "_turn_interrupt", ignored)
    rig.sid = sid
    return tid


def interrupts(rig) -> list[str]:
    return [params["turnId"] for params in rig.server.requests("turn/interrupt")]


@both
async def test_the_turn_is_asked_to_stop_again(restarts, monkeypatch, how):
    """Also a third time; its end, whenever it comes, is told as after the first stop. A 🛑 that
    was for another turn is dropped, as ever."""
    rig = await restarts("codex")
    tid = await unconfirmed(rig, monkeypatch)
    before = len(rig.posts("topic"))
    await its_actor(rig).command("!stop", turn_id="another")
    assert interrupts(rig) == [] and len(rig.posts("topic")) == before
    for asked in (1, 2):
        assert await stop(rig, monkeypatch, how) == [STOPPED_AGAIN]
        assert interrupts(rig) == [tid] * asked and state(rig) == "error"
    await told(rig, ends(rig, rig.sid, "completed", ANSWER))
    await until_true(lambda: state(rig) == "idle")
    assert rig.posts("topic").count(ANSWER) == 1 and len(rig.ended("topic")) == 2


@pytest.mark.parametrize("theirs", [False, True])
async def test_a_turn_that_has_ended_isnt_asked_nor_is_another(restarts, monkeypatch, theirs):
    """The bridge missed its end. Its answer is posted, as at a `!status`, and `!stop` is answered
    as with no turn of the topic's; a terminal's turn, if one runs since, runs on."""
    rig = await restarts("codex")
    await unconfirmed(rig, monkeypatch)
    ends(rig, rig.sid, "completed", ANSWER)  # not told
    if theirs:
        turn = {"id": "theirs", "status": "inProgress", "items": [], "started": 0}
        rig.server.threads[rig.sid]["turns"].append(turn)
    said = await stop(rig, monkeypatch, "typed")
    assert said[0] == ANSWER and said[-1] == (TURN_ELSEWHERE if theirs else NO_TURN_NOR_SUBAGENT)
    assert interrupts(rig) == [] and state(rig) == ("running" if theirs else "idle")


@both
async def test_a_refused_note_and_a_gap_leave_a_terminals_turn_alone(restarts, monkeypatch, how):
    """Zulip refused the note of the first stop, so the turn is still the session's. It ended, and
    a terminal's began, while the connection to Codex was lost: that one is no stop's."""
    monkeypatch.setattr(codex.random, "uniform", lambda low, high: 0.01)
    rig = await restarts("codex")
    sid = await running(rig)
    actor = its_actor(rig)
    rig.fake.post_failure = 502
    actor.put(StopTimeout(actor.turn["native_turn_id"]))
    await actor.inbox.join()
    ends(rig, sid, "completed", ANSWER)  # not told
    theirs = {"id": "theirs", "status": "inProgress", "items": [], "started": 0}
    rig.server.threads[sid]["turns"].append(theirs)
    await rig.server.socket.close()
    await until_true(lambda: actor.backend.mapper.active.get(sid) == "theirs" and actor.ready)
    await actor.inbox.join()
    assert actor.turn and actor.completion and actor.unconfirmed_turn
    rig.fake.post_failure = None
    said = await stop(rig, monkeypatch, how)
    assert interrupts(rig) == [] and theirs["status"] == "inProgress"
    assert ANSWER in said and said[-1] == TURN_ELSEWHERE


@pytest.mark.parametrize("between", ["status", "restart", "message", "detach"])
async def test_what_comes_between_the_two_stops(restarts, monkeypatch, between):
    """A `!status` or a restart takes the turn up, and the second stop is as the first was. A
    message waits for the turn's end, then runs. A detached session's turn is left alone."""
    rig = await restarts("codex")
    tid = await unconfirmed(rig, monkeypatch)
    if between == "restart":
        await rig.stop()
        await recovered(await rig.start())
    else:
        text = {"status": "!status", "detach": "!detach"}.get(between, "@**Test Bot** and then?")
        rig.fake.post_as(OWNER, text, "topic")
        shown = {"status": "⏳ Running", "detach": "Detached."}.get(between, "⚠️ **Bridge**")
        await until_true(lambda: rig.posts("topic")[-1].startswith(shown))
    if between == "detach":
        assert await stop(rig, monkeypatch, "reaction") == [] and interrupts(rig) == []
        return
    said = await stop(rig, monkeypatch, "typed")
    assert interrupts(rig) == [tid] and said == ([STOPPED_AGAIN] if between == "message" else [])
    await told(rig, ends(rig, rig.sid, "interrupted"))
    await rig.turns(3 if between == "message" else 2)
    await until_true(lambda: state(rig) == "idle")
    states = ["completed", "interrupted", "completed"]
    assert [turn["state"] for turn in rig.ended("topic")] == states[: len(rig.ended("topic"))]


async def test_a_claude_turn_gets_its_signals_again(restarts, monkeypatch):
    rig = await restarts("claude")
    await rig.start()
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_HANG", "1")
    rig.fake.post_as(OWNER, "@**Test Bot** a long proof", "topic")
    await until_true(lambda: rig.store().rows("turns") and rig.store().rows("turns")[0]["pgid"])
    actor = its_actor(rig)
    actor.put(StopTimeout(actor.turn["native_turn_id"]))
    await actor.inbox.join()
    assert actor.turn is None and state(rig) == "error"
    assert await stop(rig, monkeypatch, "typed") == [STOPPED_AGAIN]
    await until_true(lambda: state(rig) == "idle")
    assert [turn["state"] for turn in rig.ended("topic")] == ["interrupted"]
