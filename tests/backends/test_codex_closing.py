"""A thread the app-server is closing when its session reopens (#1646, SPEC §8.4, §8.6).

Seen on the test VM on 2026-12-23 (the pin 0.177.3): about a minute after a bridge restart that
keeps the daemon, the threads the old bridge left idle begin to close, and a `thread/resume` sent
meanwhile is refused. `FakeAppServer.close_thread` models that, `closed` its end."""

from __future__ import annotations

import asyncio
import re

import pytest

from backends.test_codex_fork import spec, turn
from backends.test_codex_lazy_open import daemon as daemon  # the fixture
from backends.test_codex_lazy_open import persisted, sessions
from zab.backends import codex
from zab.backends.codex_rpc import RpcError
from zab.core import types as t
from zab.testing.fake_codex import RpcFailure

pytestmark = pytest.mark.contract

HI = t.UserInput(text="hi", client_id="c")


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(codex, "CLOSING_LOOK_S", 0.01)


async def reopened(fake, connect):
    """One session whose thread the app-server is closing as the restarted bridge opens it."""
    (info,) = await sessions(await connect(), 1)
    fake.close_thread(info.native_id)
    backend = await connect()
    return backend, info, await backend.open_session(info.native_id, persisted(info))


async def test_a_closing_thread_opens_at_once_with_its_snapshot(daemon):
    """The snapshot is an unloaded open's, the resume is sent once, and no identity is recorded:
    whoever loads the thread next is checked. A second open while it closes sends no resume: the
    thread is loaded, and nothing vouches for it."""
    fake, connect = daemon
    backend, info, opened = await reopened(fake, connect)
    assert opened.active_turn_id is None and opened.last_turn.final_text == "FAKE_OK 1"
    assert opened.preview == "remember 0"
    assert not set(codex.APPLIED) & set(opened.settings.extra)
    with pytest.raises(t.SessionRefused):
        await backend.open_session(info.native_id, persisted(opened))
    assert len(fake.requests("thread/resume")) == 1


@pytest.mark.parametrize("told", [True, False])
async def test_the_next_turn_waits_for_the_close_then_loads_the_thread(daemon, caplog, told):
    """With `thread/closed` or without it (then `thread/read` tells), one turn, one more resume,
    sent only once the thread has closed."""
    caplog.set_level("INFO", "zab.backends.codex")
    fake, connect = daemon
    backend, info, _ = await reopened(fake, connect)
    asked = asyncio.create_task(turn(backend, info.native_id, "next"))
    await asyncio.sleep(0.05)
    assert not asked.done() and len(fake.requests("thread/resume")) == 1
    await fake.closed(info.native_id, tell=told)
    await asyncio.wait_for(asked, 5)
    assert len(fake.requests("thread/resume")) == 2
    assert len(fake.requests("turn/start")) == 2  # with the session's first
    assert not backend.closing
    logged = "\n".join(r.getMessage() for r in caplog.records)
    sid = info.native_id
    assert f"Codex is closing thread {sid}: opened without resuming it" in logged
    assert re.search(rf"Waited \d\.\d s for thread {sid} to close: closed$", logged, re.M)


async def test_a_close_that_does_not_end_is_waited_for_once_and_starts_no_turn(daemon, monkeypatch):
    """The wait is bounded. Then the identity check refuses the thread, no resume is sent and no
    turn started, and so does the reopen `!status` makes, until the thread has closed."""
    monkeypatch.setattr(codex, "CLOSING_WAIT_S", 0.05)
    fake, connect = daemon
    backend, info, opened = await reopened(fake, connect)
    with pytest.raises(t.SessionRefused):
        await backend.start_turn(info.native_id, HI)
    with pytest.raises(t.SessionRefused):
        await backend.open_session(info.native_id, persisted(opened))
    assert len(fake.requests("thread/resume")) == len(fake.requests("turn/start")) == 1
    await fake.closed(info.native_id)
    await backend.open_session(info.native_id, persisted(opened))
    await turn(backend, info.native_id, "next")


async def test_a_use_after_an_untold_close_logs_no_wait(daemon, caplog):
    """Codex's last review of #1664 (§14): the thread closed before its next use and no
    `thread/closed` came. The use's first read says so: nothing is waited for or logged."""
    caplog.set_level("INFO", "zab.backends.codex")
    fake, connect = daemon
    backend, info, _ = await reopened(fake, connect)
    await fake.closed(info.native_id, tell=False)
    await turn(backend, info.native_id, "next")
    assert "Waited" not in caplog.text and not backend.closing


@pytest.mark.parametrize("why", ["not closed", "unknown, its read was refused", "closed"])
async def test_uses_that_wait_side_by_side_log_what_ended_the_wait(
    daemon, monkeypatch, caplog, why
):
    """The review of #1664, N7: a turn and a `!btw` of one topic wait together. The first to
    give up ends the other's wait too, which then says the same, not that the thread closed;
    where it did close, both say so. Neither starts a turn on a thread still loaded."""
    caplog.set_level("INFO", "zab.backends.codex")
    fake, connect = daemon
    backend, info, _ = await reopened(fake, connect)
    sid = info.native_id
    monkeypatch.setattr(codex, "CLOSING_WAIT_S", 0.3 if why == "not closed" else 5)
    first = asyncio.create_task(backend.start_turn(sid, HI))
    await asyncio.sleep(0.05)
    monkeypatch.setattr(codex, "CLOSING_WAIT_S", 5)
    second = asyncio.create_task(backend.side_question(sid, "why?", timeout_s=5))
    await asyncio.sleep(0.05)
    if why == "closed":
        await fake.closed(sid, tell=False)
    elif why != "not closed":
        read, refused = fake._thread_read, []

        async def refuse_once(params):
            if refused:
                return await read(params)
            refused.append(params)
            raise RpcFailure(-32603, "failed to read thread")

        monkeypatch.setattr(fake, "_thread_read", refuse_once)
    async with asyncio.timeout(3):  # the second stops with the first, well before its own limit
        ended = await asyncio.gather(first, second, return_exceptions=True)
    if why != "closed":
        assert [type(e) for e in ended] == [t.SessionRefused] * 2
        assert len(fake.requests("turn/start")) == 1  # the session's first
    logged = re.findall(r"Waited \d\.\d s for thread \S+ to close: (.*)", caplog.text)
    assert logged == [why] * 2


async def test_a_fork_of_a_closing_thread_is_refused_at_once(daemon):
    """A `!fork` runs in the bot's message handler: a wait there would hold up its other topics.
    The load's own check refuses it (§8.6), also while a turn of the topic waits, which goes on;
    once the thread has closed, it forks."""
    fake, connect = daemon
    backend, info, _ = await reopened(fake, connect)
    for waiting in (False, True):
        if waiting:
            asked = asyncio.create_task(turn(backend, info.native_id, "next"))
            await asyncio.sleep(0.05)
        with pytest.raises(t.SessionRefused, match="or by this bridge before it restarted"):
            await asyncio.wait_for(backend.fork_session(info.native_id, spec("/w/f", "f")), 5)
    assert not asked.done() and not fake.requests("thread/fork")
    await fake.closed(info.native_id, tell=False)
    await asyncio.wait_for(backend.fork_session(info.native_id, spec("/w/f", "f")), 5)
    await asyncio.wait_for(asked, 5)
    assert len(fake.requests("thread/resume")) == 2  # the reopen's, and one load for both


async def test_a_fork_of_a_thread_another_client_holds_says_what_lets_it_go(daemon):
    """Codex round 5 on #1664: the thread closes, no `thread/closed` comes, and a terminal's
    client loads it before the topic's first `!fork`. The refusal is the one of any thread
    another client holds, not that it is still closing; once let go, the thread forks."""
    fake, connect = daemon
    backend, info, _ = await reopened(fake, connect)
    await fake.closed(info.native_id, tell=False)
    fake.loaded.add(info.native_id)  # the terminal's `codex resume`
    for _ in range(2):
        with pytest.raises(t.SessionRefused, match=r"quit that client if any.* or !fork again"):
            await asyncio.wait_for(backend.fork_session(info.native_id, spec("/w/f", "f")), 5)
    assert len(fake.requests("thread/resume")) == 1 and not fake.requests("thread/fork")
    fake.unload(info.native_id)
    await asyncio.wait_for(backend.fork_session(info.native_id, spec("/w/f", "f")), 5)


@pytest.mark.parametrize("fails", ["thread/turns/list", "thread/read", None])
async def test_a_thread_reopened_after_an_untold_close_is_no_longer_closing(
    daemon, monkeypatch, fails
):
    """Codex round 4 on #1664. The first reopen fails: refused as closing, and the turn list too.
    The thread closes, and no `thread/closed` comes. `!status` reopens it: with a resume, a
    read of it failing once more (`fails`), after which a `!fork` works; or unloaded, after
    which a use refused for a terminal's load is refused without a wait."""
    fake, connect = daemon
    (info,) = await sessions(await connect(), 1)
    fake.close_thread(info.native_id)

    def fail_once(method):
        name = "_" + method.replace("/", "_")
        real = getattr(fake, name)

        async def fail(params):
            monkeypatch.setattr(fake, name, real)
            raise RpcFailure(-32603, "failed to read thread")

        monkeypatch.setattr(fake, name, fail)

    fail_once("thread/turns/list")
    backend = await connect()
    with pytest.raises(RpcError, match="is closing"):
        await backend.open_session(info.native_id, persisted(info))
    await fake.closed(info.native_id, tell=False)
    if fails:
        fail_once(fails)
    await backend.open_session(info.native_id, persisted(info))
    assert (info.native_id in fake.loaded) == bool(fails) and not backend.closing
    if fails:
        await asyncio.wait_for(backend.fork_session(info.native_id, spec("/w/f", "f")), 5)
        return
    fake.loaded.add(info.native_id)  # the terminal's `codex resume`
    with pytest.raises(t.SessionRefused, match="unverified git identity"):
        await asyncio.wait_for(backend.start_turn(info.native_id, HI), 5)


@pytest.mark.parametrize("told", [False, True])
async def test_a_read_that_stalls_does_not_lengthen_the_wait(daemon, monkeypatch, caplog, told):
    """Codex round 1 on #1664: a request has 120 s of its own, and a turn's start waits here
    under the admission gate's lock. The bound is the whole wait's."""
    caplog.set_level("INFO", "zab.backends.codex")
    monkeypatch.setattr(codex, "CLOSING_WAIT_S", 0.3)
    fake, connect = daemon
    backend, info, _ = await reopened(fake, connect)

    async def stalls(native_id):
        await asyncio.Event().wait()

    monkeypatch.setattr(backend, "_read", stalls)
    if told:  # its `thread/closed` comes meanwhile: the thread is then loaded, checked
        asked = asyncio.create_task(backend.start_turn(info.native_id, HI))
        await asyncio.sleep(0.01)
        await fake.closed(info.native_id)
        assert await asyncio.wait_for(asked, 5)
        assert "to close: closed" in caplog.text
        return
    with pytest.raises(t.SessionRefused):
        await asyncio.wait_for(backend.start_turn(info.native_id, HI), 5)
    assert len(fake.requests("thread/resume")) == len(fake.requests("turn/start")) == 1
    assert "to close: not closed" in caplog.text


@pytest.mark.parametrize("held", [False, True])
async def test_a_thread_another_client_loads_after_the_close_is_refused(daemon, held):
    """#1592's rule (§5.5): the earlier record vouched for the load that closed, not for a
    terminal's since, though the app-server's run is the same; nor does this connection's own
    load (`held`), without a `thread/closed`. With one, the refusal comes at once."""
    fake, connect = daemon
    if held:
        backend = await connect()
        (info,) = await sessions(backend, 1)
        fake.close_thread(info.native_id)
        await backend.open_session(info.native_id, persisted(info))
        await fake.closed(info.native_id, tell=False)
        backend.closing.clear()  # as once the wait ended
    else:
        backend, info, _ = await reopened(fake, connect)
        await fake.closed(info.native_id)
    fake.loaded.add(info.native_id)  # the terminal's `codex resume`
    with pytest.raises(t.SessionRefused, match="unverified git identity"):
        await asyncio.wait_for(backend.start_turn(info.native_id, HI), 5)
    assert len(fake.requests("thread/resume")) == len(fake.requests("turn/start")) == 1


@pytest.mark.parametrize("loaded", [False, True])
async def test_an_attach_after_the_close_is_checked_as_any(daemon, loaded):
    """Codex round 2 on #1664 (§8.7): a close no `thread/closed` told of leaves the thread noted
    as closing. An `!attach`, whose spec has no record, is refused all the same where another
    client has loaded the thread since, and else opens it."""
    fake, connect = daemon
    backend, info, _ = await reopened(fake, connect)
    await fake.closed(info.native_id, tell=False)
    if not loaded:
        assert (await backend.open_session(info.native_id, spec("/w/x", "b"))).last_turn
        return
    fake.loaded.add(info.native_id)  # the terminal's `codex resume`
    with pytest.raises(t.SessionRefused, match="unverified git identity"):
        await backend.open_session(info.native_id, spec("/w/x", "b"))
    assert len(fake.requests("thread/resume")) == 1


def test_only_a_resumes_refusal_is_taken_for_a_closing_thread():
    """Another request refused in the same words may have done something: never this path."""
    exc = RpcError({"code": -32600, "message": "thread t is closing; retry after"})
    exc.method = "turn/start"
    assert not codex.refused_as_closing(exc, "t")
    exc.method = "thread/resume"
    assert codex.refused_as_closing(exc, "t")


@pytest.mark.parametrize(
    ("code", "message"),
    [
        (-32600, "no rollout found for thread id {}"),
        (-32600, "thread another is closing; retry thread/resume after the thread is closed"),
        (-32603, "thread {} is closing; retry thread/resume after the thread is closed"),
        (-32001, "Server overloaded; retry later."),
    ],
)
async def test_any_other_refusal_fails_the_reopen(daemon, monkeypatch, code, message):
    """Only this refusal, of this thread, opens it unread by a resume: nothing is retried."""
    fake, connect = daemon
    (info,) = await sessions(await connect(), 1)

    async def refuse(params):
        raise RpcFailure(code, message.format(info.native_id))

    monkeypatch.setattr(fake, "_thread_resume", refuse)
    backend = await connect()
    with pytest.raises(RpcError) as refused:
        await backend.open_session(info.native_id, persisted(info))
    assert refused.value.code == code and not backend.closing
    assert len(fake.requests("thread/resume")) == 1


@pytest.mark.parametrize("why", ["running", "unreadable", "unread"])
@pytest.mark.parametrize("terminal", [True, False])
async def test_a_closing_thread_without_a_settled_snapshot_fails_as_refused(
    daemon, monkeypatch, why, terminal
):
    """A turn listed in progress, a list the app-server refuses, or no `thread/read`: the
    refusal stands, rather than a snapshot recovery would settle a live turn from. No stored
    record vouches for the thread any more (#1592's rule, §5.5; Codex's P1 on #1664): it
    closes, no `thread/closed` comes, and the reopen `!status` makes is refused where a
    terminal's client has loaded it since, no resume sent; else it opens, and a turn runs."""
    fake, connect = daemon
    (info,) = await sessions(await connect(), 1)
    fake.close_thread(info.native_id)
    listed, read = fake._thread_turns_list, fake._thread_read

    async def turns_list(params):
        if why == "unreadable":
            raise RpcFailure(-32603, "failed to read thread")
        result, after = await listed(params)
        result["data"][0]["status"] = "inProgress"
        return result, after

    async def unread(params):
        raise RpcFailure(-32603, "failed to read thread")

    if why == "unread":
        monkeypatch.setattr(fake, "_thread_read", unread)
    else:
        monkeypatch.setattr(fake, "_thread_turns_list", turns_list)
    backend = await connect()
    with pytest.raises(RpcError, match="is closing"):
        await backend.open_session(info.native_id, persisted(info))
    assert info.native_id not in backend.specs  # not opened
    await fake.closed(info.native_id, tell=False)
    monkeypatch.setattr(fake, "_thread_turns_list", listed)
    monkeypatch.setattr(fake, "_thread_read", read)
    if not terminal:
        await backend.open_session(info.native_id, persisted(info))
        await turn(backend, info.native_id, "next")
        return
    fake.loaded.add(info.native_id)  # the terminal's `codex resume`
    with pytest.raises(t.SessionRefused, match="unverified git identity"):
        await backend.open_session(info.native_id, persisted(info))
    assert len(fake.requests("thread/resume")) == 1


async def test_a_load_refused_as_closing_ends_the_connections_own_record(daemon, monkeypatch):
    """The same at a next use: the load's resume was accepted and its turn list failed, so that
    this connection vouches for its retry (#818). The retry is refused as closing; the thread
    closes untold and a terminal's client loads it: the use after that is refused."""
    fake, connect = daemon
    (info,) = await sessions(await connect(), 1)
    sid = info.native_id
    fake.unload(sid)
    backend = await connect()
    await backend.open_session(sid, persisted(info))
    listed = fake._thread_turns_list

    async def unreadable(params):
        raise RpcFailure(-32603, "failed to read thread")

    monkeypatch.setattr(fake, "_thread_turns_list", unreadable)
    with pytest.raises(RpcError, match="failed to read"):
        await backend.start_turn(sid, HI)
    monkeypatch.setattr(fake, "_thread_turns_list", listed)
    fake.close_thread(sid)
    with pytest.raises(RpcError, match="is closing"):
        await backend.start_turn(sid, HI)
    await fake.closed(sid, tell=False)
    fake.loaded.add(sid)  # the terminal's `codex resume`
    with pytest.raises(t.SessionRefused, match="unverified git identity"):
        await backend.start_turn(sid, HI)
    assert len(fake.requests("turn/start")) == 1  # the session's first
