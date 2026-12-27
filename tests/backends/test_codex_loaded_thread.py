"""A Codex thread still loaded after a restart of the bridge alone is resumed as it is (#1794,
SPEC §5.6, §8.4): what its turns left running runs on.

A `thread/resume` with `config` or `developerInstructions` makes Codex shut an idle thread without
a client down and load it again. So the bridge first resumes it with its id alone, and asks Codex
whether it was loaded for this very session: the load has the mark that the bridge gives each of
its own (`load_mark`). Held by what is sent, by the environment the thread is loaded with, and by
the commands that are left (`FakeAppServer`). Whatever happens meanwhile:
`test_codex_load_sweep.py`."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from backends.test_codex_fork import check_wire, spec, turn
from backends.test_codex_lazy_open import daemon as daemon  # the fixture
from zab.backends import codex, codex_rpc
from zab.backends.codex import APPLIED, MARK, identity_config, load_mark
from zab.backends.codex_rpc import RpcError
from zab.core import types as t
from zab.testing.fake_codex import RpcFailure

pytestmark = pytest.mark.contract
JOB = ["sleep 1500"]
UNVERIFIED = "unverified git identity"


def session(name="session-1", **given) -> t.SessionSpec:
    return replace(spec("/w/x", "topic"), session=name, **given)


def stored(info: t.SessionInfo, name="session-1") -> t.SessionSpec:
    """What the core opens the session with after a restart."""
    return session(name, settings=info.settings)


async def left_running(fake, connect) -> tuple[str, t.SessionSpec]:
    """A session whose one turn has ended and left a command running, before the restart."""
    backend = await connect()
    info = await backend.create_session(session())
    await turn(backend, info.native_id, "hi")
    fake.commands[info.native_id] = list(JOB)
    return info.native_id, stored(info)


def as_it_is(fake) -> list[bool]:
    """Of each `thread/resume`, whether it names the thread alone."""
    return [
        params == {"threadId": params["threadId"], "excludeTurns": True}
        for params in fake.requests("thread/resume")
    ]


def loaded_for(fake, sid: str, who: t.SessionSpec) -> bool:
    """Whether the thread was loaded with this session's environment and instructions."""
    thread = fake.threads[sid]
    given = (thread["config"] or {}).get("shell_environment_policy.set")
    wanted = identity_config(who)["shell_environment_policy.set"]
    return given == wanted and thread["developer_instructions"] == who.context_prompt


async def terminals(fake, sid: str, *, told: bool = True, stays: bool = False) -> None:
    """A terminal's `codex resume`: the thread is loaded in its environment, and it may stay.
    `told`: this connection hears of the unload before it."""
    fake.unload(sid)
    if told:
        await fake._status(sid)
    fake.threads[sid] |= {"config": None, "developer_instructions": None}
    fake.loaded.add(sid)
    if stays:
        fake.attached.add(sid)


def when(fake, method: str, what, *, after: bool = False) -> None:
    """`what()` happens as the next request of this method arrives, or once it was handled."""
    name = "_" + method.replace("/", "_")
    real = getattr(fake, name)

    async def handle(params):
        setattr(fake, name, real)
        if not after:
            await what()
        answer = await real(params)
        if after:
            await what()
        return answer

    setattr(fake, name, handle)


def of(fake, sid: str) -> list[str]:
    """The requests about the thread's load, in order."""
    names = {"thread/resume", "thread/unsubscribe", "mcpServerStatus/list", "turn/start"}
    return [
        c["method"].split("/")[-1]
        for c in fake.calls
        if c["method"] in names and c["params"]["threadId"] == sid
    ]


async def test_the_bridges_own_load_is_resumed_as_it_is(daemon, caplog):
    """At each restart of the bridge, not the first alone. The turn after it runs with the
    environment and the instructions of the load, and its first input carries the bridge's context,
    as after every reopen (§8.4)."""
    caplog.set_level("INFO", "zab.backends.codex")
    fake, connect = daemon
    sid, who = await left_running(fake, connect)
    assert of(fake, sid) == ["start"]  # its own load: nothing to ask
    for n, said in enumerate(("one", "two"), 1):
        backend = await connect()
        opened = await backend.open_session(sid, who)
        assert opened.last_turn.final_text == f"FAKE_OK {n}" and opened.active_turn_id is None
        assert opened.settings.extra == who.settings.extra
        await turn(backend, sid, said)
        assert fake.requests("turn/start")[-1]["input"][0]["text"].startswith("<zab-context>")
        assert fake.commands[sid] == JOB and loaded_for(fake, sid, who)
    assert of(fake, sid)[1:] == ["resume", "list", "start"] * 2
    assert as_it_is(fake) == [True, True] and not fake.reloads and fake.loads == [sid]
    assert caplog.text.count(f"Codex thread {sid}: resumed as it is") == 2
    check_wire(fake)


async def test_a_turn_still_running_is_joined(daemon):
    fake, connect = daemon
    backend = await connect()
    info = await backend.create_session(session())
    fake.hold = True
    running = await turn(backend, info.native_id, "hi", wait=False)
    opened = await (await connect()).open_session(info.native_id, stored(info))
    assert opened.active_turn_id == running and as_it_is(fake) == [True]


@pytest.mark.parametrize("mark", ["read", "not read", "given up"])
async def test_a_turn_that_ends_while_the_mark_is_read_is_told(daemon, mark):
    """Its events wait for the mark, for the bridge to leave the thread where Codex can't tell it,
    or for the open's end where a `!status` is given up. Only of a turn that began meanwhile, and
    in a thread the bridge leaves, nothing is told (tests/core/test_loaded_thread.py)."""
    fake, connect = daemon
    backend = await connect()
    info = await backend.create_session(session())
    fake.hold = True
    running = await turn(backend, info.native_id, "hi", wait=False)
    while type(await backend.queue.get()) is not t.TurnStarted:
        pass
    if mark != "given up":
        backend = await connect()

    async def ends():
        await fake.finish(info.native_id)
        async with asyncio.timeout(5):
            while info.native_id not in backend.mapper.completed:  # noqa: ASYNC110
                await asyncio.sleep(0.001)
        told = [backend.queue.get_nowait() for _ in range(backend.queue.qsize())]
        assert t.TurnCompleted not in map(type, told)
        if mark == "given up":
            opening.cancel()
        if mark == "not read":
            raise RpcFailure(-32603, "failed to read MCP server status")

    async def told():  # before the snapshot, which then leaves the turn to it (#1079)
        assert t.TurnCompleted in map(type, backend.queue._queue)

    when(fake, "mcpServerStatus/list", ends)
    when(fake, "thread/turns/list", told)
    opening = asyncio.create_task(backend.open_session(info.native_id, stored(info)))
    if mark == "given up":
        with pytest.raises(asyncio.CancelledError):
            await opening
    else:
        assert (await opening).last_turn.turn_id == running
    async with asyncio.timeout(5):
        while type(event := await backend.queue.get()) is not t.TurnCompleted:
            pass
    assert event.turn_id == running


def test_the_mark_is_the_sessions_own():
    """Of the commit identity, the bot and the session, which the environment names, and nothing
    else: a new release's instructions or another setting mark no other load."""
    who = session()
    others = (
        replace(who, session="session-2"),
        replace(who, bot="other"),
        replace(who, git_identity=None),
        replace(who, git_identity=t.GitIdentity(who.git_identity.name, "x@example.org")),
    )
    assert len({load_mark(x) for x in (who, *others)}) == 5
    same = replace(who, context_prompt="new", settings=t.SessionSettings(model="m"), cwd="/w/y")
    assert load_mark(same) == load_mark(who)
    assert identity_config(who)[f"mcp_servers.{load_mark(who)}"] == {
        "command": "true",
        "enabled": False,
    }


async def test_a_forks_thread_and_a_changed_sessions_are_the_bridges_too(daemon):
    """What records a load, and what must carry the record on: a `!fork`'s child, which nothing
    is asked about either, and a `!effort`, whose settings the core stores."""
    fake, connect = daemon
    sid, who = await left_running(fake, connect)
    backend = await connect()
    await backend.open_session(sid, who)
    child = await backend.fork_session(sid, session("session-2"))
    changed = replace(child.settings, effort="high", extra={})
    child.settings = await backend.update_settings(child.native_id, changed)
    await turn(backend, child.native_id, "in the fork")
    assert of(fake, child.native_id) == ["start"]
    fake.commands[child.native_id] = list(JOB)
    await (await connect()).open_session(child.native_id, stored(child, "session-2"))
    assert as_it_is(fake) == [True, True] and fake.commands[child.native_id] == JOB


def unanswered(fake, monkeypatch):
    monkeypatch.setattr(codex, "MARK_WAIT_S", 0.01)

    async def never(params):
        await asyncio.sleep(0.05)  # and the answer, once it comes, is nobody's
        return {"data": [{"name": params["serverName"]}]}, []

    return never


def answered(result):
    def make(fake, monkeypatch):
        async def answer(params):
            return result, []

        return answer

    return make


def refused(fake, monkeypatch):
    async def fail(params):
        raise RpcFailure(-32603, "failed to read MCP server status")

    return fail


NO_MARK = {
    "a terminal's load": None,
    "an error": refused,
    "no answer in time": unanswered,
    "not a list": answered({"data": None}),
    "nothing": answered({}),
    "no name": answered({"data": [{}]}),
    "another name": answered({"data": [{"name": "lean-lsp"}]}),
}


@pytest.mark.parametrize("case", NO_MARK)
async def test_a_load_without_the_mark_is_replaced(daemon, monkeypatch, case):
    """Codex loads the thread again with this session's environment, before any turn, and what ran
    in it ends: the terminal that loaded it while the bridge was away has left. An answer that says
    nothing of the mark, or none, counts as no mark."""
    fake, connect = daemon
    sid, who = await left_running(fake, connect)
    if NO_MARK[case] is None:
        await terminals(fake, sid)
    else:
        real, says = fake._mcpServerStatus_list, NO_MARK[case](fake, monkeypatch)

        async def once(params):
            fake._mcpServerStatus_list = real
            return await says(params)

        fake._mcpServerStatus_list = once
    backend = await connect()
    opened = await backend.open_session(sid, who)
    assert of(fake, sid)[1:] == ["resume", "list", "unsubscribe", "resume", "list"]
    assert as_it_is(fake) == [True, False] and fake.reloads == [sid] and sid not in fake.commands
    assert loaded_for(fake, sid, who) and opened.settings.extra == who.settings.extra
    await turn(backend, sid, "again")
    assert of(fake, sid)[-2:] == ["list", "start"]


async def test_the_mark_is_asked_for_by_its_name_alone(daemon, monkeypatch):
    """Without `serverName` a listing may connect to servers, and the entry's `runtimeStatus` is
    null where Codex can't tell it, as after an edit of `config.toml` (the schema's words)."""
    fake, connect = daemon
    sid, who = await left_running(fake, connect)
    fake.mcp_states[load_mark(who)] = None
    await (await connect()).open_session(sid, who)
    assert fake.requests("mcpServerStatus/list") == [
        {"threadId": sid, "serverName": load_mark(who), "detail": "toolsAndAuthOnly"}
    ]
    assert as_it_is(fake) == [True]


@pytest.mark.parametrize("since", ["the bridge was away", "the connection", "the first resume"])
async def test_a_thread_a_terminal_holds_is_refused(daemon, since):
    """Codex ignores the configuration for it, so no turn may run there, however often it is asked
    and whether through another open or not. The terminal keeps the thread. Once it has left, the
    thread is the bridge's again."""
    fake, connect = daemon
    sid, who = await left_running(fake, connect)
    if since == "the bridge was away":
        await terminals(fake, sid, told=False, stays=True)
    backend = await connect()
    if since == "the connection":
        await terminals(fake, sid, stays=True)
    if since == "the first resume":
        when(fake, "thread/resume", lambda: terminals(fake, sid, stays=True))
    for _ in range(2):  # `!status` tries again
        with pytest.raises(t.SessionRefused, match=UNVERIFIED):
            await backend.open_session(sid, who)
        assert not fake.reloads and sid not in fake.held | set(backend.checked)
    asked = ["resume", "list", "unsubscribe", "resume", "list", "unsubscribe"]
    assert of(fake, sid)[1:] == asked * 2
    fake.attached.clear()
    await backend.open_session(sid, who)
    await turn(backend, sid, "again")
    assert loaded_for(fake, sid, who) and fake.reloads == [sid]
    assert len(fake.requests("turn/start")) == 2


async def test_a_load_that_another_client_overtakes_is_not_taken_for_the_bridges(daemon):
    """A thread opened unloaded, that a terminal loads between the identity check and the resume,
    the one request left to it (review of #818, N1): Codex ignored the configuration, unseen."""
    fake, connect = daemon
    sid, who = await left_running(fake, connect)
    fake.unload(sid)
    backend = await connect()
    await backend.open_session(sid, who)
    fake.threads[sid]["config"] = None
    when(fake, "thread/loaded/list", lambda: held_by_a_terminal(fake, sid), after=True)
    for _ in range(2):
        with pytest.raises(t.SessionRefused, match=UNVERIFIED):
            await turn(backend, sid, "again")
    fake.attached.clear()
    await turn(backend, sid, "again")
    assert loaded_for(fake, sid, who) and len(fake.requests("turn/start")) == 2


async def held_by_a_terminal(fake, sid: str) -> None:
    fake.loaded.add(sid)
    fake.attached.add(sid)


@pytest.mark.parametrize("at", ["thread/resume", "mcpServerStatus/list", "thread/turns/list"])
@pytest.mark.parametrize("cut", [False, True])
async def test_an_open_cut_short_leaves_the_thread_unchecked(daemon, monkeypatch, at, cut):
    """Cancelled (a `!btw`'s deadline), or its connection lost, before the mark was read: a turn
    asked for without another open reads it first, of a session open before too."""
    monkeypatch.setattr(codex.random, "uniform", lambda low, high: 0.005)  # the reconnect's pause
    fake, connect = daemon
    sid, who = await left_running(fake, connect)
    backend = await connect()
    await backend.open_session(sid, who)
    await reconnected(fake, backend)
    await terminals(fake, sid, told=False)

    async def stop():
        await fake.socket.close() if cut else opening.cancel()

    when(fake, at, stop)
    opening = asyncio.create_task(backend.open_session(sid, who))
    with pytest.raises(t.BackendUnavailable if cut else asyncio.CancelledError):
        await opening
    await up(backend)
    await turn(backend, sid, "again")
    assert loaded_for(fake, sid, who)


async def up(backend) -> None:
    async with asyncio.timeout(5):
        while not (backend.ready.is_set() and backend.rpc and backend.rpc.up):  # noqa: ASYNC110
            await asyncio.sleep(0.002)


async def reconnected(fake, backend) -> None:
    """The connection ends, and the bridge connects again to the same run of the app-server."""
    before = backend.rpc
    await fake.socket.close()
    async with asyncio.timeout(5):
        while backend.rpc is before:  # noqa: ASYNC110
            await asyncio.sleep(0.002)
    await up(backend)


async def test_a_turn_after_a_reconnect_reads_the_mark_first(daemon, monkeypatch):
    """Though the session wasn't opened again: a new connection holds no thread, so a terminal may
    have loaded it."""
    monkeypatch.setattr(codex.random, "uniform", lambda low, high: 0.005)
    fake, connect = daemon
    sid, who = await left_running(fake, connect)
    backend = await connect()
    await backend.open_session(sid, who)
    await reconnected(fake, backend)
    await terminals(fake, sid, told=False)
    await turn(backend, sid, "again")
    assert loaded_for(fake, sid, who)


async def test_a_thread_archived_and_loaded_by_a_terminal_is_read_again(daemon):
    """An archive ends the bridge's hold with no `thread/closed`: only the status tells (0.177.3's
    source, `prepare_thread_for_removal`). The terminal that brought it back has left."""
    fake, connect = daemon
    sid, who = await left_running(fake, connect)
    backend = await connect()
    await backend.open_session(sid, who)
    await fake._status(sid)  # `idle`: no news of its load
    await backend.lookup_session(sid)  # any answer: what came before it has been read
    await turn(backend, sid, "again")
    assert as_it_is(fake) == [True]
    await terminals(fake, sid)
    await backend.lookup_session(sid)
    await turn(backend, sid, "again")
    assert loaded_for(fake, sid, who) and as_it_is(fake) == [True, True, False]


@pytest.mark.parametrize("at", ["before it goes out", "in the pause of an overloaded one"])
async def test_a_turn_isnt_sent_into_a_thread_archived_meanwhile(daemon, monkeypatch, at):
    """The bridge's last look, as after a `thread/closed` (#1626)."""
    monkeypatch.setattr(codex_rpc, "RETRY_PAUSE_S", 0.01)
    fake, connect = daemon
    sid, who = await left_running(fake, connect)
    backend = await connect()
    await backend.open_session(sid, who)
    starts, settle = len(fake.requests("turn/start")), backend._settle_resets

    async def settled(native_id):
        await terminals(fake, sid)
        await backend.lookup_session(sid)
        return await settle(native_id)

    async def overloaded():
        await terminals(fake, sid)
        raise RpcFailure(-32001, "Server overloaded; retry later.")

    if at == "before it goes out":
        monkeypatch.setattr(backend, "_settle_resets", settled)
        refused, sent = pytest.raises(t.SessionRefused, match="closed this session's thread"), 0
    else:
        when(fake, "turn/start", overloaded)
        refused, sent = pytest.raises(RpcError, match="overloaded"), 1
    with refused:
        await turn(backend, sid, "again")
    assert len(fake.requests("turn/start")) == starts + sent
    monkeypatch.setattr(backend, "_settle_resets", settle)
    await turn(backend, sid, "again")
    assert loaded_for(fake, sid, who)


async def test_a_thread_given_up_at_a_status_is_read_before_its_next_turn(daemon, monkeypatch):
    """`!status` of an open session, while Codex can't answer for its load: the bridge has let the
    thread go, so it hears no more of it, and a terminal may load it."""
    fake, connect = daemon
    sid, who = await left_running(fake, connect)
    backend = await connect()
    await backend.open_session(sid, who)
    with monkeypatch.context() as patch:
        patch.setattr(fake, "_mcpServerStatus_list", refused(fake, patch))
        fake.attached.add(sid)
        for asked in (who, session()):  # the second by an `!attach`, with no record: none is made
            with pytest.raises(t.SessionRefused, match=UNVERIFIED):
                await backend.open_session(sid, asked)
    assert t.SessionChanged not in map(type, backend.queue._queue)
    fake.attached.clear()
    await terminals(fake, sid, told=False)
    await turn(backend, sid, "again")
    assert loaded_for(fake, sid, who)


async def test_a_turn_that_ended_as_the_bridge_left_the_thread_is_reported(daemon):
    """Between its two resumes the bridge hears nothing: what the first one's subscription told of
    a turn is no newer than the list read after the second."""
    fake, connect = daemon
    sid, who = await left_running(fake, connect)
    await terminals(fake, sid)
    thread = fake.threads[sid]
    theirs = {"id": "t9", "status": "inProgress", "items": [], "started": 0}

    async def begins():
        thread["turns"].append(theirs)
        await fake._send(fake._note("turn/started", threadId=sid, turn=fake._turn_json(theirs)))

    async def ends():
        fake._completion(thread, theirs, "completed", "theirs")

    when(fake, "mcpServerStatus/list", begins)
    when(fake, "thread/unsubscribe", ends)
    backend = await connect()
    opened = await backend.open_session(sid, who)
    assert (opened.active_turn_id, opened.last_turn.turn_id) == (None, "t9")
    assert loaded_for(fake, sid, who) and sid not in backend.mapper.active


async def test_a_refused_resume_is_tried_again_as_it_was(daemon):
    fake, connect = daemon
    sid, who = await left_running(fake, connect)
    backend = await connect()

    async def fail():
        raise RpcFailure(-32603, "resume failed")

    when(fake, "thread/resume", fail)
    with pytest.raises(RpcError):
        await backend.open_session(sid, who)
    await backend.open_session(sid, who)
    assert as_it_is(fake) == [True, True] and fake.commands[sid] == JOB


async def test_a_thread_the_bridge_cannot_leave_is_refused(daemon):
    """Codex then ignores the configuration, which the mark tells."""
    fake, connect = daemon
    sid, who = await left_running(fake, connect)
    await terminals(fake, sid)
    backend = await connect()

    async def fail():
        raise RpcFailure(-32603, "unsubscribe failed")

    when(fake, "thread/unsubscribe", fail)
    with pytest.raises(t.SessionRefused, match=UNVERIFIED):
        await backend.open_session(sid, who)
    await backend.open_session(sid, who)
    assert loaded_for(fake, sid, who)


async def test_a_loaded_thread_that_is_closing_is_opened_unloaded(daemon):
    """#1646, for the resume without a configuration: refused, and nothing vouches from then on."""
    fake, connect = daemon
    sid, who = await left_running(fake, connect)
    fake.close_thread(sid)
    backend = await connect()
    opened = await backend.open_session(sid, who)
    assert as_it_is(fake) == [True] and sid in backend.mapper.closed
    assert not set(APPLIED) & set(opened.settings.extra)
    await fake.closed(sid)
    await turn(backend, sid, "again")
    assert as_it_is(fake) == [True, False] and loaded_for(fake, sid, who)


# --- a session `!attach`ed to a thread that was loaded for another one (SPEC §5.6)


async def attached(fake, connect) -> tuple[str, t.SessionSpec]:
    """`!detach`, then `!attach` elsewhere, on the connection that holds the thread. An `!attach`
    brings no record (§8.7)."""
    sid, who = await left_running(fake, connect)
    backend = await connect()
    await backend.open_session(sid, who)
    other = session("session-2", settings=t.SessionSettings(approval="never"))
    for _ in range(2):  # and a `!status` after it
        opened = await backend.open_session(sid, other)
        assert opened.settings.extra[MARK] == load_mark(who) and not fake.reloads
        other = stored(opened, "session-2")
    await turn(backend, sid, "elsewhere")
    assert fake.commands[sid] == JOB and loaded_for(fake, sid, who)
    return sid, other


async def test_a_thread_attached_elsewhere_is_loaded_for_its_session_at_the_restart(daemon):
    fake, connect = daemon
    sid, other = await attached(fake, connect)
    opened = await (await connect()).open_session(sid, other)
    assert fake.reloads == [sid] and loaded_for(fake, sid, other)
    assert opened.settings.extra[MARK] == load_mark(other)


@pytest.mark.parametrize("holder", ["a turn", "a terminal"])
async def test_a_thread_attached_elsewhere_and_held_at_the_restart_is_joined(daemon, holder):
    """The commits have the right author, and `ZAB_SESSION` is the first session's, as before
    #1794. The record tells which mark to look for: a terminal's own load is refused."""
    fake, connect = daemon
    sid, other = await attached(fake, connect)
    if holder == "a turn":
        running = {"id": "t9", "status": "inProgress", "items": [], "started": 0}
        fake.threads[sid]["turns"].append(running)
    else:
        fake.attached.add(sid)
    opened = await (await connect()).open_session(sid, other)
    assert not fake.reloads and fake.commands[sid] == JOB
    assert opened.active_turn_id == ("t9" if holder == "a turn" else None)
    assert opened.settings.extra == other.settings.extra
    if holder == "a terminal":
        await terminals(fake, sid, told=False, stays=True)
        with pytest.raises(t.SessionRefused, match=UNVERIFIED):
            await (await connect()).open_session(sid, other)


async def test_a_thread_attached_elsewhere_is_joined_after_a_reconnect(daemon, monkeypatch):
    """Though Codex had unloaded it in this process, for the bridge's own load: the record names
    the mark of a later one."""
    monkeypatch.setattr(codex.random, "uniform", lambda low, high: 0.005)
    fake, connect = daemon
    sid, who = await left_running(fake, connect)
    await terminals(fake, sid)
    backend = await connect()
    await backend.open_session(sid, who)
    other = stored(await backend.open_session(sid, session("session-2")), "session-2")
    await reconnected(fake, backend)
    fake.attached.add(sid)
    opened = await backend.open_session(sid, other)
    assert fake.reloads == [sid] and opened.settings.extra[MARK] == load_mark(who)


# --- the upgrade from a release before #1794, and back


def older(who: t.SessionSpec) -> dict:
    """What v0.2.27 gives with each load: no mark."""
    config = identity_config(who)
    del config[f"mcp_servers.{load_mark(who)}"]
    return config


async def before_the_upgrade(fake, connect) -> tuple[str, t.SessionSpec]:
    """A thread that v0.2.27 loaded, and its record."""
    sid, who = await left_running(fake, connect)
    fake.threads[sid]["config"] = older(who)
    extra = {k: v for k, v in who.settings.extra.items() if k != MARK}
    return sid, replace(who, settings=replace(who.settings, extra=extra))


async def back(fake, connect, sid: str, who: t.SessionSpec) -> None:
    """v0.2.27 opens the loaded thread: its one resume, whose answer it takes for its own load. Its
    record names the identity and the run of the app-server, both as they were, and it leaves the
    mark that it doesn't know."""
    backend = await connect()
    given = {"config": older(who), "developerInstructions": who.context_prompt}
    await backend._call("thread/resume", threadId=sid, excludeTurns=True, **given)


async def test_the_upgrade_loads_the_thread_again_once(daemon):
    fake, connect = daemon
    sid, who = await before_the_upgrade(fake, connect)
    opened = await (await connect()).open_session(sid, who)
    assert as_it_is(fake) == [True, False] and fake.reloads == [sid] and loaded_for(fake, sid, who)
    fake.commands[sid] = list(JOB)
    await (await connect()).open_session(sid, stored(opened))
    assert as_it_is(fake) == [True, False, True] and fake.commands[sid] == JOB


@pytest.mark.parametrize("holder", ["a turn", "a terminal"])
async def test_the_upgrade_refuses_a_thread_that_is_held_until_it_is_free(daemon, holder):
    """Its load has no mark and could as well be a terminal's, whatever the record says. What runs
    in it goes on, and once it is free the thread is loaded again, with the turn's answer read."""
    fake, connect = daemon
    sid, who = await before_the_upgrade(fake, connect)
    theirs = {"id": "t9", "status": "inProgress", "items": [], "started": 0}
    if holder == "a turn":
        fake.threads[sid]["turns"].append(theirs)
    else:
        fake.attached.add(sid)
    for _ in range(2):
        backend = await connect()
        for _ in range(2):
            with pytest.raises(t.SessionRefused, match=UNVERIFIED):
                await backend.open_session(sid, who)
    assert not fake.reloads and fake.commands[sid] == JOB
    theirs["status"] = "completed"
    fake.attached.clear()
    opened = await backend.open_session(sid, who)
    assert (opened.last_turn.turn_id == "t9") == (holder == "a turn")
    assert fake.reloads == [sid] and loaded_for(fake, sid, who)


@pytest.mark.parametrize("restarted", [False, True])
@pytest.mark.parametrize("told", ["the unload", "its close too"])
async def test_the_record_of_an_older_release_vouches_for_no_load(daemon, told, restarted):
    """Codex tells the bridge that the thread was unloaded, and a terminal has it since. Refused,
    then and after the bridge's next start, which has only the record (Codex round 3 of #1798)."""
    fake, connect = daemon
    sid, who = await before_the_upgrade(fake, connect)
    backend = await connect()
    if told == "its close too":
        await fake.closed(sid)
        await held_by_a_terminal(fake, sid)
        fake.threads[sid]["config"] = None
    else:
        await terminals(fake, sid, stays=True)
    await backend.lookup_session(sid)  # it has heard of both
    for _ in range(2):
        with pytest.raises(t.SessionRefused, match=UNVERIFIED):
            await backend.open_session(sid, who)
        while not backend.queue.empty():  # the core stores what it is told
            if type(event := backend.queue.get_nowait()) is t.SessionChanged:
                who = replace(who, settings=event.settings)
        if restarted:
            backend = await connect()
    fake.attached.clear()
    fake.unload(sid)
    await backend.open_session(sid, who)
    await turn(backend, sid, "again")
    assert loaded_for(fake, sid, who)


async def test_back_to_the_release_before_and_up_again(daemon):
    """There the thread is loaded again at each restart, as before, without a mark. So at the next
    upgrade it is loaded once more: the record's mark isn't believed."""
    fake, connect = daemon
    sid, who = await left_running(fake, connect)
    await back(fake, connect, sid, who)
    assert fake.reloads == [sid] and sid not in fake.commands
    await (await connect()).open_session(sid, who)
    assert fake.reloads == [sid, sid] and loaded_for(fake, sid, who)


async def test_a_turn_that_runs_over_a_second_upgrade_is_refused_until_it_ends(daemon):
    """As at the first one, though the record names a mark by then: v0.2.27's load has none."""
    fake, connect = daemon
    sid, who = await left_running(fake, connect)
    await back(fake, connect, sid, who)
    running = {"id": "t9", "status": "inProgress", "items": [], "started": 0}
    fake.threads[sid]["turns"].append(running)
    backend = await connect()
    with pytest.raises(t.SessionRefused, match=UNVERIFIED):
        await backend.open_session(sid, who)
    running["status"] = "completed"
    opened = await backend.open_session(sid, who)
    assert opened.last_turn.turn_id == "t9" and loaded_for(fake, sid, who)
