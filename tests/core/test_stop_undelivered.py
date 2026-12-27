"""`!stop` and 🛑 while the answer of the topic's turn waits for Zulip (#1801, SPEC §7.7): that turn
has ended, and Codex's interrupt would reach the turn that the thread runs by then, a terminal's.
The real `Runtime` on the fake Zulip and `FakeAppServer`."""

from __future__ import annotations

import asyncio

import pytest
from test_answer_kept import ANSWER, ends, running, told
from test_fork import OWNER
from test_fork import restarts as restarts
from test_lazy_reopen import until_true

from zab.core.commands import NO_TURN_NOR_SUBAGENT, TURN_ELSEWHERE
from zab.core.session import ANSWER_WAITS, StopTimeout

pytestmark = pytest.mark.integration
both = pytest.mark.parametrize("how", ["typed", "reaction"])


def its_actor(rig):
    (actor,) = rig.runtime.bridges[0].actors.values()
    return actor


async def stop(rig, monkeypatch, how: str) -> list[str]:
    """What the bot has posted once it handled a typed `!stop`, or a 🛑 on its status message."""
    actor, done, before = its_actor(rig), asyncio.Event(), len(rig.posts("topic"))
    real = actor.command

    async def command(*given, **more):
        await real(*given, **more)
        done.set()

    monkeypatch.setattr(actor, "command", command)
    if how == "typed":
        rig.fake.post_as(OWNER, "!stop", "topic")
    else:
        emoji = {"reaction_type": "unicode_emoji", "emoji_code": "1f6d1"}
        turn = actor.turn or actor.unconfirmed_turn
        on = {"user_id": OWNER, "message_id": turn["status_message_id"]}
        rig.fake.emit({"type": "reaction", "op": "add"} | emoji | on)
    async with asyncio.timeout(10):
        await done.wait()
    return [post for post in rig.posts("topic")[before:] if post != "!stop"]


async def refused(rig, sid: str) -> None:
    """The turn has ended, and Zulip refuses its answer, and the warning that it waits."""
    rig.fake.post_failure = 502
    await told(rig, ends(rig, sid, "completed", ANSWER))
    await until_true(lambda: rig.store().rows("turns")[-1]["state"] == "delivery_pending")
    await its_actor(rig).inbox.join()
    rig.fake.post_failure = None


@both
async def test_a_terminals_turn_runs_on_when_the_topics_answer_waits(restarts, monkeypatch, how):
    rig = await restarts("codex")
    sid = await running(rig)
    await refused(rig, sid)
    theirs = {"id": "theirs", "status": "inProgress", "items": [], "started": 0}
    rig.server.threads[sid]["turns"].append(theirs)
    began = rig.server._turn_json(theirs)
    await told(rig, [rig.server._note("turn/started", threadId=sid, turn=began)])
    # the turn that an interrupt goes to
    await until_true(lambda: its_actor(rig).backend.mapper.active.get(sid) == "theirs")
    said = await stop(rig, monkeypatch, how)
    assert theirs["status"] == "inProgress" and not rig.server.requests("turn/interrupt")
    # a 🛑 is for the turn whose status message has it, which has ended: dropped
    assert said == ([f"{TURN_ELSEWHERE}\n{ANSWER_WAITS}"] if how == "typed" else [])
    rig.fake.post_as(OWNER, "!status", "topic")  # as the answer says
    await until_true(lambda: ANSWER in rig.posts("topic"))
    assert rig.posts("topic").count(ANSWER) == 1


async def test_with_no_other_turn_it_says_that_none_runs_and_that_the_answer_waits(
    restarts, monkeypatch
):
    rig = await restarts("codex")
    await refused(rig, await running(rig))
    said = await stop(rig, monkeypatch, "typed")
    assert said == [f"{NO_TURN_NOR_SUBAGENT}\n{ANSWER_WAITS}"]


@both
@pytest.mark.parametrize("unconfirmed", [False, True])
async def test_a_turn_that_has_not_ended_is_stopped(restarts, monkeypatch, how, unconfirmed):
    """`unconfirmed`: an earlier stop's 30 s are over (§7.7), and Zulip refused the note that says
    so. The note waits as an answer does, but the turn may still run."""
    rig = await restarts("codex")
    sid = await running(rig)
    actor = its_actor(rig)
    tid = actor.turn["native_turn_id"]
    if unconfirmed:
        rig.fake.post_failure = 502
        actor.put(StopTimeout(tid))
        await actor.inbox.join()
        rig.fake.post_failure = None
        assert actor.completion and actor.unconfirmed_turn
    await stop(rig, monkeypatch, how)
    assert rig.server.requests("turn/interrupt") == [{"threadId": sid, "turnId": tid}]
    await until_true(lambda: rig.store().rows("turns")[-1]["state"] == "interrupted")
