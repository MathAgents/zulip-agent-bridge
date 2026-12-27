"""The order of a round's reopens (#1788, SPEC §7.8.1): a session with something to do waits for
at most one of those that have nothing to do. On the test VM, a message caught up at a start of the
bridge waited for the reopen of 2,500 other sessions. Held by the order of the reopens, never by
the clock: the made-up backends and the patched ones below hold a reopen until what must come
behind it has come."""

import asyncio

import pytest
from test_fork import OWNER
from test_fork import restarts as restarts
from test_idle_stop import left_running, status
from test_lazy_reopen import recovered, thread, until_true
from test_reopen import deliver, info, settle
from test_reopen import world as world

from zab.core import types as t
from zab.core.commands import stopped_subagents
from zab.core.fork import defer_fork
from zab.core.session import Delivery, Reopen, StopTimeout

pytestmark = pytest.mark.integration


async def a_turn(world, actor):  # cut by the restart, or still running
    await deliver(actor, world, "work")
    assert actor.turn


async def an_unconfirmed_stop(world, actor):
    await a_turn(world, actor)
    actor.put(StopTimeout("turn1"))
    await settle(actor)
    assert actor.unconfirmed_turn and not actor.turn


async def a_held_message(world, actor):
    actor.ready = False
    await deliver(actor, world, "work")
    assert world.store.held(actor.row["id"])


async def a_held_command(world, actor):
    actor.ready = False
    mid = await actor.poster.client.send(1, actor.row["topic"], "!effort high")
    actor.put(("!effort high", Delivery(mid, 20, "Tester", "!effort high")))
    await settle(actor)
    assert actor.deferred


async def a_fork(world, actor):  # kept by an earlier run, or caught up
    message = {"id": 1, "stream_id": 1, "subject": actor.row["topic"], "sender_id": 20}
    defer_fork(world.store, "b", message, "!fork count", "Tester")


async def a_command_behind_the_reopen(world, actor):
    """In the inbox alone, once the test has put it there."""


KINDS = [
    a_turn,
    an_unconfirmed_stop,
    a_held_message,
    a_held_command,
    a_fork,
    a_command_behind_the_reopen,
]


@pytest.mark.parametrize("something", KINDS)
async def test_a_session_with_something_to_do_is_reopened_first(world, something):
    actors = [await world.make(f"s{i}") for i in range(4)]
    await something(world, actors[3])
    opened = []

    async def open_session(native, spec):
        opened.append(native)
        await asyncio.sleep(0)  # as a read in a thread, or a daemon's answer
        return info(world, native)

    world.backend.open_session.side_effect = open_session
    request = Reopen()
    for actor in actors:
        actor.put(request)
    if something is a_command_behind_the_reopen:
        actors[3].put(("!status",))
    await settle(*actors)
    assert opened == ["s0", "s3", "s1", "s2"]
    assert all(actor.ready for actor in actors)


async def held_round(world, actors, *, fails=False):
    """A round whose first reopen is held: the reopened, in order, and the event that lets the
    first go on, or fail as a backend that has gone down."""
    opened, go = [], asyncio.Event()

    async def open_session(native, spec):
        opened.append(native)
        if len(opened) == 1:
            await go.wait()
            if fails:
                raise t.BackendUnavailable("down")
        return info(world, native)

    world.backend.open_session.side_effect = open_session
    request = Reopen()
    for actor in actors:
        actor.put(request)
    await until_true(lambda: opened)
    return opened, go


async def rounds_at_each_step(world):
    """A round of four at each of the loop's steps, from just before its first reopen's end to past
    its last: its actors, its request, the reopens begun and those over."""
    for steps in range(6):
        actors = [await world.make(f"{steps}-{i}") for i in range(4)]
        opened, over, go = [], [], asyncio.Event()

        async def open_session(native, spec, opened=opened, over=over, go=go):
            opened.append(native[-1])
            await go.wait()
            over.append(native[-1])
            return info(world, native)

        world.backend.open_session.side_effect = open_session
        request = Reopen()
        for actor in actors:
            actor.put(request)
        await until_true(lambda opened=opened: opened)
        go.set()
        for _ in range(steps):
            await asyncio.sleep(0)
        yield actors, request, opened, over


async def test_what_comes_as_a_reopen_ends_waits_for_one_more_at_most(world):
    """Of the reopens not over when a command comes, whatever the moment, one at most is before
    its session's (Codex round 1 on #1793)."""
    async for actors, request, opened, over in rounds_at_each_step(world):
        came = len(over)
        actors[3].put(("!status",))
        await settle(*actors)
        assert opened.index("3") <= came + 1, (came, opened)
        assert sorted(opened) == ["0", "1", "2", "3"] and not request.taken


async def test_a_session_closed_as_its_turn_comes_passes_it_on(world):
    async for actors, request, opened, _ in rounds_at_each_step(world):
        actors[1].runner.cancel()
        async with asyncio.timeout(10):
            await settle(actors[0], *actors[2:])
        assert set(opened) >= {"0", "2", "3"} and not request.taken


async def test_a_session_closed_while_it_waits_holds_up_no_other(world):
    """The first has something to do, so that the second is the one of the others that waits
    beside it, and the third and the fourth wait behind the second."""
    actors = [await world.make(f"s{i}") for i in range(4)]
    await a_held_message(world, actors[0])
    opened, go = await held_round(world, actors)
    for closed in actors[1:3]:
        await closed.close()
        closed.put(Delivery(1, 20, "Tester", "late"))  # nothing takes it, and nothing fails
    go.set()
    async with asyncio.timeout(10):
        await settle(actors[0], actors[3])
    assert opened == ["s0", "s3"] and actors[3].ready


async def test_a_message_that_came_before_the_backend_went_down_is_first_in_the_next_round(world):
    """Down in the middle of a round, and up again: the round stops, no session goes to
    `error`, and the next one reopens each once, that of the message first."""
    actors = [await world.make(f"s{i}") for i in range(4)]
    last = actors[3]
    opened, go = await held_round(world, actors, fails=True)
    mid = await last.poster.client.send(1, "s3", "work")
    last.put(Delivery(mid, 20, "Tester", "work"))
    await asyncio.sleep(0)  # its wait ends as the next event comes

    async def open_again(native, spec):
        opened.append(native)
        # until the message is held, its ⏳ and notice posted, and the second reopen taken
        await until_true(lambda: (world.store.held("s3") and last.inbox.empty()) or last.turn)
        return info(world, native)

    request = Reopen()
    for actor in actors:
        actor.put(("!backend-down",))
        actor.put(request)
    world.backend.open_session.side_effect = open_again
    go.set()
    await settle(*actors)
    assert opened == ["s0", "s0", "s3", "s1", "s2"]
    assert all(actor.ready for actor in actors) and last.turn
    assert {actor.row["state"] for actor in actors} == {"idle", "running"}


def watch(monkeypatch, backend, hold):
    """The threads whose reopen begins, in order; the first one's waits for `hold`."""
    opened = []
    open_session = type(backend).open_session

    async def watched(self, native, spec):
        opened.append(native)
        if len(opened) == 1:
            await hold()
        return await open_session(self, native, spec)

    monkeypatch.setattr(type(backend), "open_session", watched)
    return opened


async def earlier_run(rig, topics, then=None):
    """A session in each topic, from a run of the bridge that has ended; `then` comes last in it,
    given their threads."""
    runtime = await rig.start()
    for topic in topics:
        rig.fake.post_as(OWNER, f"@**Test Bot** remember {topic}", topic)
        await rig.turns(1, topic)
    ids = [thread(rig, topic) for topic in topics]
    backend = next(iter(runtime.backends.values()))
    if then:
        await then(ids)
    await rig.stop()
    return ids, backend


@pytest.mark.parametrize("kind", ["claude", "codex"])
async def test_a_message_caught_up_waits_for_one_reopen_at_most(restarts, monkeypatch, kind):
    """Its own ⏳ goes out before its session takes the reopen, by when the others all have
    theirs: that session came last."""
    rig = await restarts(kind)
    topics = ("one", "two", "three", "four")
    ids, backend = await earlier_run(rig, topics)
    rig.fake.post_as(OWNER, "@**Test Bot** what did I ask?", "four")

    async def until_it_waits():
        actor = rig.runtime.bridges[0].actors[ids[3]]
        await until_true(lambda: rig.store().held(actor.row["id"]) and actor.inbox.empty())

    opened = watch(monkeypatch, backend, until_it_waits)
    runtime = await rig.start()
    await rig.turns(2, "four")
    await recovered(runtime)
    assert opened == [ids[0], ids[3], ids[1], ids[2]]
    assert {r["state"] for r in runtime.store.rows("sessions")} == {"idle"}


async def test_a_side_question_caught_up_waits_for_one_reopen_at_most(restarts, monkeypatch):
    """A `!btw` leaves nothing in its actor's inbox or in the store, and looks for its session once
    a second: the round knows of it from the start, not from the next look on (Codex round 2 on
    #1793)."""
    rig = await restarts("claude")
    ids, backend = await earlier_run(rig, ("one", "two", "three", "four"))
    rig.fake.post_as(OWNER, "!btw what did I ask?", "four")

    async def all_there():
        actors = rig.runtime.bridges[0].actors.values()
        await until_true(lambda: all(actor.inbox.empty() for actor in actors))

    opened = watch(monkeypatch, backend, all_there)
    await recovered(await rig.start())
    assert opened == [ids[0], ids[3], ids[1], ids[2]]
    await until_true(lambda: any("[btw]" in post for post in rig.posts("four")))
    assert not rig.runtime.bridges[0].actors[ids[3]].asked


async def test_what_comes_during_the_round_waits_for_one_reopen_at_most(restarts, monkeypatch):
    """A message, `!status`, and the two that leave nothing in the actor's inbox: a `!fork`,
    kept in the store, and a `!btw`, which looks for the session to be open."""
    rig = await restarts("claude")
    topics = ("one", "two", "message", "status", "fork", "btw")
    ids, backend = await earlier_run(rig, topics)
    go = asyncio.Event()
    opened = watch(monkeypatch, backend, go.wait)
    runtime = await rig.start()
    await until_true(lambda: opened)
    actors = runtime.bridges[0].actors
    assert all(actors[native].aside for native in ids[1:])

    rig.fake.post_as(OWNER, "@**Test Bot** what did I ask?", "message")
    rig.fake.post_as(OWNER, "!status", "status")
    rig.fake.post_as(OWNER, "!fork count the cases", "fork")
    rig.fake.post_as(OWNER, "!btw which case is hard?", "btw")
    await until_true(lambda: not any(actors[native].aside for native in ids[2:]))
    assert actors[ids[1]].aside and len(opened) == 1
    go.set()
    await rig.turns(2, "message")
    await rig.turns(1, "fork ⑂ 1")
    await recovered(runtime)
    assert opened[0] == ids[0] and set(opened[1:5]) == set(ids[2:]) and opened[5] == ids[1]
    assert any("Idle" in post for post in rig.posts("status"))


def watch_idle(monkeypatch, backend, idle, *holds):
    """As `watch`, by the sessions with nothing to do: the reopen of the first of `idle` waits for
    the first of `holds`, that of the second for the next. What a hold waits for has therefore
    come before the reopen of any further one."""
    opened, holds = [], iter(holds)
    open_session = type(backend).open_session

    async def watched(self, native, spec):
        opened.append(native)
        if native in idle and (hold := next(holds, None)):
            await hold()
        return await open_session(self, native, spec)

    monkeypatch.setattr(type(backend), "open_session", watched)
    return opened


async def test_codex_threads_still_loaded_hold_up_one_reopen_at_most(restarts, monkeypatch):
    """The bridge alone restarts, and Codex's daemon still holds every thread loaded. It loads none
    of them again (`FakeAppServer.reloads`), since each is the bridge's own load (#1794); before,
    each took 2 s on the test VM. Ten topics have nothing to do. The answer to a message caught up,
    that of a turn that ended while the bridge was away, and those of a new topic, caught up or
    come in the round, are all out after one of the ten. Over a second, nearly all of it the twelve
    sessions' first turns."""
    rig = await restarts("codex")

    async def a_long_job(ids):
        rig.server.hold = True
        rig.fake.post_as(OWNER, "@**Test Bot** a long job", "ended")
        await until_true(lambda: any(r["state"] == "running" for r in rig.store().rows("sessions")))

    topics = ("ended", *(f"idle {n}" for n in range(10)), "message")
    ids, _ = await earlier_run(rig, topics[:6])  # two runs: twelve near a bot's request budget
    more, backend = await earlier_run(rig, topics[6:], a_long_job)
    ids += more
    rig.server.hold = False
    turn = rig.server.threads[ids[0]]["turns"][-1]
    rig.server._completion(rig.server.threads[ids[0]], turn, "completed", "the job's answer")
    rig.fake.post_as(OWNER, "@**Test Bot** what did I ask?", "message")
    rig.fake.post_as(OWNER, "@**Test Bot** a first question", "new")

    async def all_wait():
        """The message's session is in the round, behind this reopen. A topic that comes now is
        answered at once."""
        actor = rig.runtime.bridges[0].actors[ids[-1]]
        await until_true(lambda: rig.store().held(actor.row["id"]) and actor.inbox.empty())
        rig.fake.post_as(OWNER, "@**Test Bot** another first question", "newer")
        await rig.turns(1, "newer")

    async def all_answered():
        await rig.turns(2, "ended")
        await rig.turns(2, "message")
        await rig.turns(1, "new")

    opened = watch_idle(monkeypatch, backend, ids[1:-1], all_wait, all_answered)
    runtime = await rig.start()
    await recovered(runtime)
    new = thread(rig, "new")
    first = [native for native in opened if native in ids[1:-1]][:2]
    assert set(opened[: opened.index(first[1])]) == {ids[0], first[0], ids[-1], new}
    assert sorted(opened) == sorted([*ids, new])  # each once
    assert not rig.server.reloads
    assert rig.posts("ended")[-1] == "the job's answer"
    assert {r["state"] for r in runtime.store.rows("sessions")} == {"idle"}


async def test_a_stop_after_a_restart_waits_for_one_reopen_at_most(restarts, monkeypatch):
    """A Codex turn ended with its sub-agent running, and the bridge alone restarts: a `!stop`
    sent once it is up, with the round under way, stops the sub-agent after one reopen of the
    others. It was the last of the round's (end-to-end scenario 17: 37.7 s)."""
    rig = await restarts("codex")
    left = []

    async def a_subagent(ids):
        rig.server.hold = True
        rig.fake.post_as(OWNER, "@**Test Bot** check it in a sub-agent", "stop")
        left.append(await left_running(rig.server, ids[-1], lambda: rig.turns(2, "stop")))

    ids, backend = await earlier_run(rig, ("one", "two", "three", "stop"), a_subagent)

    async def sent():
        actor = rig.runtime.bridges[0].actors[ids[-1]]
        await until_true(lambda: actor.aside)  # behind the others, with nothing to do
        rig.fake.post_as(OWNER, "!stop", "stop")
        await until_true(lambda: not actor.aside)

    async def stopped():
        await until_true(lambda: stopped_subagents(1) in rig.posts("stop"))

    opened = watch_idle(monkeypatch, backend, ids[:-1], sent, stopped)
    await recovered(await rig.start())
    assert opened == [ids[0], ids[-1], ids[1], ids[2]]
    assert status(rig.server, left[0]) == "interrupted"
