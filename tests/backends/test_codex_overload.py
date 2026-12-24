"""What the bridge checked before a request still holds when the request is sent again after
"Server overloaded" (-32001), and at a refused resume or a `!stop`'s walk (issue #1626, left by
#1592; SPEC §5.5, §8.2, §8.4, §8.10). Against `FakeAppServer`; Codex itself never runs here, and
no overloaded answer of the real one is recorded. And what the thread's own close outdates while
the bridge loads it for a turn (what #1695 left of #1626)."""

from __future__ import annotations

import asyncio
import time

import pytest

from backends.test_codex_btw import QUESTION, parent_with_a_turn
from backends.test_codex_fork import codex as codex  # the fixture
from backends.test_codex_fork import spec, turn
from backends.test_codex_lazy_open import daemon as daemon  # the fixture
from backends.test_codex_lazy_open import (
    overloaded,
    persisted,
    sessions,
    subagent_across_a_restart,
    woken,
)
from backends.test_codex_subagents import status, stops
from zab.backends import codex_rpc
from zab.backends.codex_rpc import RpcError
from zab.core import types as t
from zab.testing.fake_codex import RpcFailure

pytestmark = pytest.mark.contract


def terminal_takes(fake, sid):
    """The thread closes, which every connection is told, and a terminal's client loads it."""

    async def taken():
        await fake.closed(sid)
        fake.loaded.add(sid)

    return taken


@pytest.mark.parametrize("code", [-32001, -32603])
async def test_a_refused_resume_never_restores_a_load_that_closed_meanwhile(
    daemon, monkeypatch, code
):
    """Item 1 (review of #1615, N1): a thread this connection started closes, and a terminal's
    client loads it, while the resume of an `!attach` waits for its answer, an error. The
    connection's own load is gone, so the next attach is checked and refused (§5.5), where the
    refused one's cleanup had put the record back and the terminal's load was attached to."""
    fake, connect = daemon
    backend = await connect()
    (made,) = await sessions(backend, 1)
    sid, take = made.native_id, terminal_takes(fake, made.native_id)

    async def refuse(params):
        await take()
        raise RpcFailure(code, "resume failed")

    with monkeypatch.context() as patch:
        patch.setattr(fake, "_thread_resume", refuse)
        with pytest.raises(RpcError):
            await backend.open_session(sid, spec("/w/x", "topic"))
    assert sid not in backend.resumed
    with pytest.raises(t.SessionRefused, match="unverified git identity"):
        await backend.open_session(sid, spec("/w/x", "topic"))
    assert len(fake.requests("thread/resume")) == 1


@pytest.mark.parametrize("paused", [False, True])
async def test_an_overloaded_turn_start_never_runs_in_a_load_made_meanwhile(
    daemon, monkeypatch, paused
):
    """Item 2: the thread closes, and a terminal's client loads it, before the overloaded answer
    to `turn/start` or in the pause after it. The turn isn't sent into that client's
    environment: it fails as overloaded, and the next use checks the thread, and is refused."""
    fake, connect = daemon
    backend = await connect()
    (made,) = await sessions(backend, 1)
    sid = made.native_id
    starts = len(fake.requests("turn/start"))
    take, tasks = terminal_takes(fake, sid), []

    async def in_the_pause():
        async def later():
            await asyncio.sleep(0.02)  # the answer is on its way; the pause is 80 ms at least
            await take()

        tasks.append(asyncio.create_task(later()))

    overloaded(fake, monkeypatch, "turn/start", in_the_pause if paused else take)
    monkeypatch.setattr(codex_rpc, "RETRY_PAUSE_S", 0.1 if paused else 0.01)
    with pytest.raises(RpcError, match="overloaded"):
        await backend.start_turn(sid, t.UserInput(text="hi", client_id="c-hi"))
    assert len(fake.requests("turn/start")) == starts + 1
    with pytest.raises(t.SessionRefused, match="unverified git identity"):
        await backend.start_turn(sid, t.UserInput(text="hi", client_id="c-hi"))
    assert len(fake.requests("turn/start")) == starts + 1


async def test_each_retry_of_a_turn_start_checks_the_thread_again(daemon, monkeypatch):
    """Item 2, after a further pause (the review of #1695, N5): Codex is overloaded twice, and the
    terminal's client takes the thread in the second pause. The turn isn't sent a third time."""
    fake, connect = daemon
    backend = await connect()
    (made,) = await sessions(backend, 1)
    starts, take = len(fake.requests("turn/start")), terminal_takes(fake, made.native_id)

    async def refuse(params):
        if len(fake.requests("turn/start")) == starts + 2:
            await take()
        raise RpcFailure(-32001, "Server overloaded; retry later.")

    monkeypatch.setattr(codex_rpc, "RETRY_PAUSE_S", 0.01)
    monkeypatch.setattr(fake, "_turn_start", refuse)
    with pytest.raises(RpcError, match="overloaded"):
        await backend.start_turn(made.native_id, t.UserInput(text="hi", client_id="c-hi"))
    assert len(fake.requests("turn/start")) == starts + 2


@pytest.mark.parametrize("during", ["list", "settings"])
@pytest.mark.parametrize("taken", [False, True])
async def test_a_load_that_closes_before_its_turn_goes_out_is_not_used(
    daemon, monkeypatch, during, taken
):
    """The review of #1695, N1: after a wake, the first turn loads the thread, which closes
    while the load reads the thread's turns, or later, before the turn goes out. A terminal's
    client may have loaded it since, in its own environment (§5.5): the turn isn't sent into
    that load, where the close was forgotten. The next use loads the thread again, checked. Nor is
    the load that closed reported as the session's, for a later start of the bridge to trust."""
    fake, connect = daemon
    backend, sid, _ = await woken(fake, connect)
    starts, listed, settled = (
        len(fake.requests("turn/start")),
        fake._thread_turns_list,
        backend._settle_resets,
    )
    closes = []

    async def close():
        closes.append(sid)
        await (terminal_takes(fake, sid)() if taken else fake.closed(sid))

    async def list_turns(params):
        if during == "list" and not closes and sid in fake.loaded:
            await close()
        return await listed(params)

    async def settle(native_id):
        if during == "settings" and not closes:
            await close()
            await backend._read(sid)  # any request: the close is handled before its answer
        return await settled(native_id)

    monkeypatch.setattr(fake, "_thread_turns_list", list_turns)
    monkeypatch.setattr(backend, "_settle_resets", settle)
    with pytest.raises(t.SessionRefused, match="closed this session's thread"):
        await backend.start_turn(sid, t.UserInput(text="hi", client_id="c-hi"))
    assert closes and len(fake.requests("turn/start")) == starts
    if during == "list":
        while not isinstance(event := backend.queue.get_nowait(), t.SessionChanged):
            pass
        assert event.session_id == sid and "applied_instance" not in event.settings.extra
    if taken:
        with pytest.raises(t.SessionRefused, match="unverified git identity"):
            await backend.start_turn(sid, t.UserInput(text="hi", client_id="c-hi"))
        assert len(fake.requests("turn/start")) == starts
    else:
        await turn(backend, sid, "again")
        assert fake.loaded == {sid} and len(fake.requests("thread/resume")) == 2


async def test_a_reopen_whose_load_closes_stores_no_record_of_it(daemon, monkeypatch):
    """The same at a reopen: the bridge alone restarted, and the thread it resumes closes while
    the resume reads the turns. The session is open, unloaded; the settings the core stores have
    no record of that load, so after another restart of the bridge a terminal's load of the
    thread is refused (§5.5)."""
    fake, connect = daemon
    (made,) = await sessions(await connect(), 1)
    sid, listed = made.native_id, fake._thread_turns_list
    backend = await connect()

    async def closes(params):
        await fake.closed(sid)
        return await listed(params)

    with monkeypatch.context() as patch:
        patch.setattr(fake, "_thread_turns_list", closes)
        opened = await backend.open_session(sid, persisted(made))
    assert opened.last_turn and sid in backend.mapper.closed
    fake.loaded.add(sid)  # a terminal's client
    backend = await connect()
    with pytest.raises(t.SessionRefused, match="unverified git identity"):
        await backend.open_session(sid, persisted(opened))


async def test_an_earlier_loads_close_told_during_the_resume_leaves_the_new_load(
    daemon, monkeypatch
):
    """The other side of it: `thread/closed` of the load before this one, handled while the
    resume waits for its answer. The answer says that the thread is loaded now, and by the
    bridge: its turn runs, where a mark kept from that close would have the next use refuse the
    bridge's own load, which its subscription keeps loaded."""
    fake, connect = daemon
    backend, sid, _ = await woken(fake, connect)
    resume = fake._thread_resume

    async def after_the_close(params):
        await fake._send(fake._note("thread/closed", threadId=sid))
        return await resume(params)

    monkeypatch.setattr(fake, "_thread_resume", after_the_close)
    for text in ("hi", "and again"):
        await turn(backend, sid, text)
    assert len(fake.requests("thread/resume")) == 1


async def test_a_load_taken_during_the_resume_is_checked_when_the_list_fails(daemon, monkeypatch):
    """Codex on #1751: the close of the earlier load is told, and a terminal's client loads the
    thread, before Codex answers the resume, whose list of turns then fails. The close stands for
    the retry: the load that answered may be the terminal's, so it is checked, and refused."""
    fake, connect = daemon
    backend, sid, _ = await woken(fake, connect)
    resume, take = fake._thread_resume, terminal_takes(fake, sid)

    async def taken_first(params):
        await take()
        return await resume(params)

    async def fails(params):
        raise RpcFailure(-32603, "list failed")

    with monkeypatch.context() as patch:
        patch.setattr(fake, "_thread_resume", taken_first)
        patch.setattr(fake, "_thread_turns_list", fails)
        with pytest.raises(RpcError, match="list failed"):
            await backend.start_turn(sid, t.UserInput(text="hi", client_id="c-hi"))
    with pytest.raises(t.SessionRefused, match="unverified git identity"):
        await backend.start_turn(sid, t.UserInput(text="hi", client_id="c-hi"))


async def test_an_overloaded_turn_start_is_sent_again_while_the_thread_is_loaded(
    daemon, monkeypatch
):
    """Item 2, what it keeps: an ordinary turn under load is sent again, and runs once."""
    fake, connect = daemon
    backend = await connect()
    (made,) = await sessions(backend, 1)
    turns = len(fake.threads[made.native_id]["turns"])
    overloaded(fake, monkeypatch, "turn/start")
    await turn(backend, made.native_id, "hi")
    assert len(fake.threads[made.native_id]["turns"]) == turns + 1


@pytest.mark.parametrize("leftover", [False, True])
async def test_a_stop_spares_the_subagent_of_a_terminals_turn_begun_during_its_walk(
    daemon, monkeypatch, leftover
):
    """Item 3: `!stop` read the thread idle; a terminal's client then starts a turn on it, which
    spawns a sub-agent, before the walk lists the loaded threads. That turn's sub-agent runs on,
    and the answer is that a turn runs elsewhere. Of a sub-agent left by an ended turn, the same:
    the walk can't tell them apart, and the next `!stop` after the terminal's turn stops both."""
    fake, connect = daemon
    backend, made, left = await subagent_across_a_restart(fake, connect)
    sid = made.native_id
    if not leftover:
        await fake.finish(left)
    listed, spawned = fake._thread_loaded_list, []

    async def after_a_terminals_turn(params):
        if not spawned:
            fake._load(fake.threads[sid])
            begun = {"id": "turn-terminal", "status": "inProgress", "items": []}
            fake.threads[sid]["turns"].append(begun | {"started": int(time.time())})
            spawned.append(await fake.spawn(sid))
        return await listed(params)

    monkeypatch.setattr(fake, "_thread_loaded_list", after_a_terminals_turn)
    with pytest.raises(t.TurnElsewhere):
        await backend.stop_subagents(sid)
    assert not stops(fake) and status(fake, spawned[0]) == "inProgress"
    fake.threads[sid]["turns"][-1]["status"] = "completed"
    assert await backend.stop_subagents(sid) == t.SubagentStop(1 + leftover)


async def test_a_stop_beside_a_terminals_turn_without_subagents_says_so(daemon):
    """Item 3: the read before the walk stays: with no sub-agent there is no interrupt to read
    the status before, and "no turn runs" would be wrong of a thread a terminal's turn runs on."""
    fake, connect = daemon
    backend = await connect()
    (made,) = await sessions(backend, 1)
    begun = {"id": "turn-terminal", "status": "inProgress", "items": [], "started": 0}
    fake.threads[made.native_id]["turns"].append(begun)
    with pytest.raises(t.TurnElsewhere):
        await backend.stop_subagents(made.native_id)


async def test_a_terminals_turn_begun_between_two_interrupts_keeps_the_count(daemon, monkeypatch):
    """Item 3: the terminal's turn starts after the walk stopped one sub-agent. The other is
    left alone, and the answer counts the one stopped and says that one may still run."""
    fake, connect = daemon
    backend, made, _ = await subagent_across_a_restart(fake, connect)
    sid, interrupt = made.native_id, fake._turn_interrupt
    source = {"subAgent": {"thread_spawn": {"parent_thread_id": sid, "depth": 1}}}
    other = fake._new_thread({}, "/w/x", parent=sid, source=source, session=sid)
    other["turns"].append({"id": "turn-o", "status": "inProgress", "items": [], "started": 0})

    async def then_a_terminals_turn(params):
        fake._load(fake.threads[sid])
        begun = {"id": "turn-terminal", "status": "inProgress", "items": [], "started": 0}
        fake.threads[sid]["turns"].append(begun)
        return await interrupt(params)

    monkeypatch.setattr(fake, "_turn_interrupt", then_a_terminals_turn)
    assert await backend.stop_subagents(sid) == t.SubagentStop(1, unseen=True)
    assert len(stops(fake)) == 1


async def test_the_turn_elsewhere_is_looked_for_on_the_topics_thread(daemon, monkeypatch):
    """Item 3 below a sub-agent (the review of #1695, N5): a sub-agent's own sub-agent runs, and a
    terminal's turn starts on the topic's thread during the walk. The status read before the
    interrupt is the topic's thread's, not that of the sub-agent above it, which is idle."""
    fake, connect = daemon
    backend, made, child = await subagent_across_a_restart(fake, connect)
    sid, listed = made.native_id, fake._thread_loaded_list
    below = await fake.spawn(child)
    await fake.finish(child)

    async def after_a_terminals_turn(params):
        fake._load(fake.threads[sid])
        begun = {"id": "turn-terminal", "status": "inProgress", "items": [], "started": 0}
        fake.threads[sid]["turns"].append(begun)
        return await listed(params)

    monkeypatch.setattr(fake, "_thread_loaded_list", after_a_terminals_turn)
    with pytest.raises(t.TurnElsewhere):
        await backend.stop_subagents(sid)
    assert not stops(fake) and status(fake, below) == "inProgress"


@pytest.mark.parametrize("state", ["connected", None])
async def test_an_overloaded_side_question_checks_its_mcp_servers_again(codex, monkeypatch, state):
    """Item 4: an MCP server comes on for the side question's fork in the pause before its
    `turn/start` is sent again. The check that they are off is made again before the retry, and
    refuses it. (Whether anything can bring one into a loaded fork is not known: the fake's
    `mcp_states` says so here.) With none on, the question is answered."""
    fake, backend = codex
    sid, _ = await parent_with_a_turn(fake, backend)

    async def server_comes_on():
        if state:
            fake.mcp_states = {"lean-lsp": state}

    sent = overloaded(fake, monkeypatch, "turn/start", server_comes_on)
    if state is None:
        assert await backend.side_question(sid, QUESTION, timeout_s=10) == "FAKE_OK 2"
    else:
        with pytest.raises(ValueError, match="MCP servers aren't off for the side question"):
            await backend.side_question(sid, QUESTION, timeout_s=10)
    child = sent[0]["threadId"]
    order = [
        c["method"]
        for c in fake.calls
        if c["params"].get("threadId") == child and c["method"] != "thread/unsubscribe"
    ]
    again = ["mcpServerStatus/list", "turn/start"]
    assert order == again * 2 if state is None else order == [*again, "mcpServerStatus/list"]
    assert not backend.side and child not in fake.threads
