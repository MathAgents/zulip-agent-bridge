"""A Codex turn of a detached session is settled by the list of its thread's turns, at a start and
at later looks ten minutes apart, whether or not the bridge can open the thread (#1802, SPEC
§7.8.1). The real `Runtime` on the fake Zulip and `FakeAppServer`; the rules with a mocked backend
are in `test_detached.py`."""

import asyncio
from dataclasses import replace

import pytest
from test_bridge import bridge as bridge
from test_bridge import user_message
from test_detached import detach, listed
from test_fork import OWNER
from test_fork import restarts as restarts
from test_lazy_reopen import recovered, thread, until_true
from test_loaded_thread import before_the_upgrade

from backends.test_codex_loaded_thread import terminals, when
from zab.backends import codex, codex_rpc
from zab.config import BotConfig
from zab.core import bridge as bridge_module
from zab.core import types as t
from zab.core.bridge import BotBridge
from zab.testing.fake_codex import RpcFailure
from zab.zulip.client import ZulipClient

pytestmark = pytest.mark.integration

LISTS = "_thread_turns_list"
#: The requests that read, and neither load a thread nor subscribe to it.
READS = {"thread/read", "thread/turns/list"}


#: How a turn ends, and its answer: Codex records it, and when.
ENDS = {"by itself": ("completed", "THE ANSWER"), "by a stop": ("interrupted", None)}


class Looks:
    """The ten minutes between two looks go by when a test says so."""

    def __init__(self) -> None:
        self.waiting: list[asyncio.Future] = []

    async def sleep(self, delay: float) -> None:
        self.waiting.append(asyncio.get_running_loop().create_future())
        await self.waiting[-1]

    async def __call__(self) -> None:
        """One goes by, and the look after it is over."""
        self.pass_by()
        await until_true(lambda: self.waiting)

    def pass_by(self) -> None:
        (due,) = [passed for passed in self.waiting if not passed.done()]
        self.waiting.clear()
        due.set_result(None)


@pytest.fixture
def looks(monkeypatch):
    monkeypatch.setattr(codex_rpc, "RETRY_PAUSE_S", 0)  # after "Server overloaded"
    looks = Looks()
    monkeypatch.setattr(bridge_module, "metrics_sleep", looks.sleep)
    return looks


def asked(rig, since: int = 0) -> set[str]:
    return {call["method"] for call in rig.server.calls[since:]}


async def left_running(rig, *, upgrade: bool = False) -> tuple[str, dict]:
    """A topic detached while its second turn runs, and the bridge stopped: its thread, and the
    turn's row. `upgrade`: by a release whose loads have no mark (#1794)."""
    if upgrade:
        sid = await before_the_upgrade(rig)
    else:
        await rig.start()
        rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
        await rig.turns(1)
        sid = thread(rig, "topic")
    rig.server.hold = True
    rig.fake.post_as(OWNER, "@**Test Bot** a long proof", "topic")
    await until_true(lambda: rig.store().rows("turns", state="running"))
    (turn,) = rig.store().rows("turns", state="running")
    rig.fake.post_as(OWNER, "!detach", "topic")
    await until_true(lambda: rig.store().rows("sessions")[0]["state"] == "detached")
    await rig.stop()
    unheard(rig, sid)
    return sid, turn


def unheard(rig, sid: str) -> None:
    """A new connection hears of a thread's turns only once it has resumed it."""
    rig.server.left.add(sid)


def state(rig, turn) -> str:
    (row,) = rig.store().rows("turns", id=turn["id"])
    assert (row["ended_at"] is None) == (row["state"] == "running")
    return row["state"]


def overloaded(monkeypatch, fake, method: str, times: int = 99) -> list:
    """Codex answers the next `times` of these requests with "Server overloaded"."""
    real, left = getattr(fake, method), [None] * times

    async def handle(params):
        if left:
            left.pop()
            raise RpcFailure(-32001, "Server overloaded; retry later.")
        return await real(params)

    monkeypatch.setattr(fake, method, handle)
    return left


@pytest.mark.parametrize("ends", ["completed", "failed"])
@pytest.mark.parametrize("load", ["own", "older", "terminal", "overloaded"])
async def test_a_detached_turn_over_a_restart_is_settled(restarts, monkeypatch, looks, load, ends):
    """The four ways of #1798's fresh review (8043281664): the thread has this session's own load;
    it has an older release's, with the turn running over the upgrade; the turn ended while the
    bridge was away, and a terminal has loaded the thread and stays; Codex is overloaded. The row
    said `running` until the next start in all but the first."""
    rig = await restarts("codex")
    sid, turn = await left_running(rig, upgrade=load == "older")
    fake, posts = rig.server, rig.posts("topic")

    def end() -> list:
        thread = fake.threads[sid]
        return fake._completion(thread, thread["turns"][-1], ends, "THE ANSWER")

    if load == "terminal":
        end()
        await terminals(fake, sid, told=False, stays=True)
    left = overloaded(monkeypatch, fake, "_thread_resume") if load == "overloaded" else []
    since = len(fake.calls)
    await recovered(await rig.start())
    if load == "terminal":  # at once, and nothing opened the thread
        assert state(rig, turn) == ends
        assert {method for method in asked(rig, since) if method.startswith("thread/")} == READS
    else:
        assert state(rig, turn) == "running"
        for told in end():
            await fake._send(told)
        if load == "own":  # heard: no look is needed
            await until_true(lambda: state(rig, turn) == ends)
        await rig.runtime.bridges[0].backend.lookup_session(sid)  # what came before it is read
        assert state(rig, turn) == (ends if load == "own" else "running")
        left.clear()
        since = len(fake.calls)
        await looks()
        assert asked(rig, since) == (READS if load != "own" else set())
        assert state(rig, turn) == ends
    since = len(fake.calls)
    await looks()
    assert not fake.calls[since:]  # no such row is left
    assert rig.posts("topic") == posts and not rig.server.reloads
    (row,) = rig.store().rows("sessions")
    assert row["state"] == "detached" and len(fake.requests("turn/start")) == 2


@pytest.mark.parametrize("fails", [LISTS, "_thread_read", "_thread_resume"])
async def test_a_recovery_that_fails_is_tried_again(restarts, monkeypatch, looks, fails):
    """Whichever of its requests did. A look that fails too leaves the row, and the next one
    settles it; one that finds the turn running leaves it, and opens nothing."""
    rig = await restarts("codex")
    sid, turn = await left_running(rig)
    left = overloaded(monkeypatch, rig.server, fails)
    since = len(rig.server.calls)
    await recovered(await rig.start())
    assert ("thread/resume" in asked(rig, since)) == (fails == "_thread_resume")
    since = len(rig.server.calls)
    await looks()
    assert state(rig, turn) == "running" and asked(rig, since) <= READS
    left.clear()
    await looks()
    assert state(rig, turn) == "running" and asked(rig, since) == READS
    await rig.server.finish(sid, "THE ANSWER")
    assert state(rig, turn) == "running"  # its end isn't heard
    await looks()
    assert state(rig, turn) == "completed" and asked(rig, since) == READS


async def test_a_turn_that_ends_before_its_thread_is_opened(restarts, monkeypatch):
    """It ran when the recovery read the list; it failed, and a terminal's turn after it completed,
    before the open, which reports the newest ended turn alone (Codex round 1 on #1804)."""
    rig = await restarts("codex")
    sid, turn = await left_running(rig)
    thread = rig.server.threads[sid]

    async def end_and_another():
        rig.server._completion(thread, thread["turns"][-1], "failed", "THE ANSWER")
        thread["turns"].append({"id": "t9", "status": "completed", "items": [], "started": 0})

    when(rig.server, "thread/resume", end_and_another)
    await recovered(await rig.start())
    assert state(rig, turn) == "failed"


def reports_an_error(monkeypatch, fake) -> None:
    """Codex reports an error beside the running turn once a request has read the thread's status
    and the next one asks for the list."""
    objects, lists, error = fake._thread_json, fake._turn_json, []

    async def report():
        error.append(True)

    when(fake, "thread/turns/list", report)

    def listed_as(listed, *args):
        runs = error and listed["status"] == "inProgress"
        return lists(listed, *args) | ({"status": "interrupted"} if runs else {})

    def read_as(read):
        failed = error and read["id"] in fake.loaded
        return objects(read) | ({"status": {"type": "systemError"}} if failed else {})

    monkeypatch.setattr(fake, "_turn_json", listed_as)
    monkeypatch.setattr(fake, "_thread_json", read_as)


async def test_a_start_leaves_a_turn_in_a_thread_with_an_error(restarts, monkeypatch, looks):
    """The open succeeds, and its list says `interrupted` of the turn that runs on. The row stays,
    and the turn's end is heard, since the open subscribed to the thread."""
    rig = await restarts("codex")
    sid, turn = await left_running(rig)
    reports_an_error(monkeypatch, rig.server)
    await recovered(await rig.start())
    assert state(rig, turn) == "running" and "thread/resume" in asked(rig)
    await rig.server.finish(sid, "THE ANSWER")
    await until_true(lambda: state(rig, turn) == "completed")


async def test_a_start_settles_a_turn_stopped_in_a_thread_with_an_error(
    restarts, monkeypatch, looks
):
    """Its end was recorded before the start. Were it taken for one that may still run, the open
    would keep the thread loaded, in `systemError`, and the row `running` (Codex round 7 on
    #1804)."""
    rig = await restarts("codex")
    sid, turn = await left_running(rig)
    thread, since = rig.server.threads[sid], len(rig.server.calls)
    rig.server._completion(thread, thread["turns"][-1], *ENDS["by a stop"])
    reports_an_error(monkeypatch, rig.server)
    await recovered(await rig.start())
    assert state(rig, turn) == "interrupted" and "thread/resume" not in asked(rig, since)


@pytest.mark.parametrize("ends", [*ENDS, "with its daemon", "before another"])
async def test_a_turn_in_a_thread_with_an_error_may_still_run(restarts, monkeypatch, looks, ends):
    """An error that Codex reports beside a running turn sets the thread to `systemError` until its
    next turn, and the list says `interrupted` of the turn that runs on (0.177.3's source,
    `thread_status.rs`): each look leaves the row, which holds off idle stop. A turn that ends is
    listed as it ended, with the time. One whose end Codex didn't record is over once the thread
    isn't loaded, or another turn has begun there."""
    monkeypatch.setattr(codex, "THREAD_PAGE", 1)  # the newest is the first page's
    rig = await restarts("codex")
    sid, turn = await left_running(rig)
    fake, thread = rig.server, rig.server.threads[sid]
    overloaded(monkeypatch, fake, "_thread_resume")
    await recovered(await rig.start())
    reports_an_error(monkeypatch, fake)
    since = len(fake.calls)
    await looks()
    await looks()
    assert state(rig, turn) == "running" and asked(rig, since) == READS
    info = await rig.runtime.bridges[0].backend.lookup_session(sid, turn["native_turn_id"])
    assert info.active_turn_id == turn["native_turn_id"] and info.last_turn is None
    if ends in ENDS:
        fake._completion(thread, thread["turns"][-1], *ENDS[ends])
    else:
        thread["turns"][-1]["status"] = "interrupted"
    if ends == "with its daemon":
        fake.unload(sid)
    elif ends == "before another":
        await looks()
        assert state(rig, turn) == "running"  # nothing tells it from one that runs on
        # which runs on beside an error of its own: the first is over all the same
        thread["turns"].append({"id": "t9", "status": "inProgress", "items": [], "started": 0})
    await looks()
    assert state(rig, turn) == ENDS.get(ends, ["interrupted"])[0]
    assert asked(rig, since) == READS


@pytest.mark.parametrize("by", ["a look", "a start"])
@pytest.mark.parametrize("gone", [False, True])
async def test_a_turn_with_others_after_it_keeps_its_own_status(
    restarts, monkeypatch, looks, by, gone
):
    """The thread is attached in another topic once the turn has ended, and works there: the old
    row is settled as its turn ended, beyond the list's first page, and `interrupted` only where
    the thread doesn't have it. The new session's rows stay as they are."""
    monkeypatch.setattr(codex, "THREAD_PAGE", 2)
    rig = await restarts("codex")
    sid, turn = await left_running(rig)
    fake = rig.server
    left = overloaded(monkeypatch, fake, "_thread_resume")
    await recovered(await rig.start())
    await fake.finish(sid, "THE ANSWER")
    fake.unload(sid)
    fake.hold = False
    left.clear()
    rig.fake.post_as(OWNER, f"@**Test Bot** !attach {sid}", "elsewhere")
    await until_true(lambda: any("Last answer" in post for post in rig.posts("elsewhere")))
    for n in range(1, 5):
        rig.fake.post_as(OWNER, "@**Test Bot** and then?", "elsewhere")
        await rig.turns(n, "elsewhere")
    (new,) = rig.store().rows("sessions", topic="elsewhere")
    rows = rig.store().rows("turns", session_id=new["id"])
    assert state(rig, turn) == "running" and len(rows) == 4
    if gone:
        fake.threads[sid]["turns"] = fake.threads[sid]["turns"][2:]
    posts = [rig.posts(topic) for topic in ("topic", "elsewhere")]
    if by == "a look":
        await looks()
    else:
        await rig.stop()
        await recovered(await rig.start())
    assert state(rig, turn) == ("interrupted" if gone else "completed")
    assert rig.store().rows("turns", session_id=new["id"]) == rows
    assert [rig.posts(topic) for topic in ("topic", "elsewhere")] == posts


@pytest.mark.parametrize("ends", ["after it", "during it", "before it"])
async def test_an_attach_while_a_look_reads(restarts, monkeypatch, looks, ends):
    """The thread is attached in another topic while a look waits for the list. A turn that still
    ran is the new session's: the attach retires the old row, and the answer comes there, once.
    One that had ended is settled in the old row, the only one it has."""
    rig = await restarts("codex")
    sid, turn = await left_running(rig)
    fake, posts = rig.server, rig.posts("topic")
    left = overloaded(monkeypatch, fake, "_thread_resume") if ends == "before it" else []
    await recovered(await rig.start())
    if ends == "before it":  # unheard
        await fake.finish(sid, "THE ANSWER")
        fake.unload(sid)
        left.clear()
    real, reading, go = codex.CodexBackend.lookup_session, asyncio.Event(), asyncio.Event()

    async def lookup(self, native_id, turn=None):
        info = None if ends == "during it" else await real(self, native_id, turn)
        if turn:
            reading.set()
            await go.wait()
        return info or await real(self, native_id, turn)

    monkeypatch.setattr(codex.CodexBackend, "lookup_session", lookup)
    looks.pass_by()
    await until_true(reading.is_set)
    rig.fake.post_as(OWNER, f"@**Test Bot** !attach {sid}", "elsewhere")
    await until_true(lambda: any("Last answer" in post for post in rig.posts("elsewhere")))
    assert state(rig, turn) == ("running" if ends == "before it" else "superseded")
    if ends == "during it":
        await fake.finish(sid, "THE ANSWER")
    go.set()
    await until_true(lambda: looks.waiting)
    if ends == "after it":
        await fake.finish(sid, "THE ANSWER")
    if ends != "before it":
        await rig.turns(1, "elsewhere")
    (new,) = rig.store().rows("sessions", topic="elsewhere")
    states = [row["state"] for row in rig.store().rows("turns", session_id=new["id"])]
    assert states == ([] if ends == "before it" else ["completed"])
    assert state(rig, turn) == ("completed" if ends == "before it" else "superseded")
    answers = [post for post in rig.posts("elsewhere") if post == "THE ANSWER"]
    assert rig.posts("topic") == posts and len(answers) == len(states)


async def test_an_attach_while_a_recovery_reads_opens_the_thread_alone(bridge):
    """At a reconnect the turn still runs, and the thread is attached in another topic while the
    recovery waits for the list: no open follows with the old session's spec, which would stand
    in for the new session's, and its row is the attach's to retire."""
    from zab.core import detached

    b, fake, backend = bridge
    _, turn = await detach(b, fake, forget=False)
    backend.open_session.return_value = info = listed(backend)

    async def lookup(sid, turn=None):
        if turn:
            await user_message(b, fake, "@**Test Bot** !attach native", topic="new")
        return info

    backend.lookup_session.side_effect = lookup
    await detached.recover(b)
    new = b.actors["native"].row["id"]
    assert {call.args[1].session for call in backend.open_session.call_args_list} == {new}
    assert b.store.rows("turns", id=turn["id"])[0]["state"] == "superseded"
    assert b.actors["native"].turn["state"] == "running"


async def test_an_attach_that_takes_the_turn_over_gets_its_end_from_codex_alone(bridge):
    """The thread is attached in another topic while a look waits for the list, and the list then
    has the turn's end. The new session's actor isn't told by the look, which has no answer: it
    would post "(no final message)", and drop the end that Codex tells it, the answer with it."""
    from zab.core import detached

    b, fake, backend = bridge
    _, turn = await detach(b, fake, forget=False)
    backend.open_session.return_value = runs = listed(backend)
    last = t.TurnSummary(turn_id="turn1", status=t.TurnStatus.COMPLETED)
    ended = replace(runs, active_turn_id=None, last_turn=last)

    async def lookup(sid, turn=None):
        if not turn:
            return runs
        await user_message(b, fake, "@**Test Bot** !attach native", topic="new")
        return ended

    backend.lookup_session.side_effect = lookup
    await detached.recover(b, again=True)
    new = b.actors["native"]
    await new.inbox.join()
    assert b.store.rows("turns", id=turn["id"])[0]["state"] == "superseded"
    assert new.turn["state"] == "running" and new.row["topic"] == "new"
    told = t.TurnCompleted(session_id="native", turn_id="turn1", status=last.status)
    new.put(replace(told, final_text="THE ANSWER"))
    await new.inbox.join()
    posts = [m["content"] for m in fake.messages.values() if m["subject"] == "new"]
    assert "THE ANSWER" in posts and "(no final message)" not in posts


@pytest.mark.parametrize("by, again", [("its bot", True), ("its bot", False), ("a peer", True)])
async def test_an_attach_in_progress_keeps_the_turn_and_its_sender(bridge, monkeypatch, by, again):
    """The turn ends while an attach by another user posts its card, and a look, or a recovery,
    reads the list then. The old session's actor isn't told: it would delete the name of the turn's
    sender, and a failure would mention who attached it (Codex round 3 on #1804). Nor does the
    recovery open the thread with the old session's spec."""
    from zab.core import detached

    b, fake, backend = bridge
    _, turn = await detach(b, fake, forget=False)
    name = b.store.get(f"turn_sender:{turn['id']}")
    fake.members.append({"user_id": 21, "full_name": "Colleague", "is_bot": False})
    if by == "a peer":
        client = ZulipClient("https://zulip.example", "other", "decoy", transport=fake.transport)
        bot = BotConfig("other", "unused", "codex", [20, 21])
        other = BotBridge(b.config, bot, b.store, backend, b.manager, b.renderer, b.slots, client)
        b.peers = other.peers = [b, other]
        await other.start()
        other.listener.cancel()
    else:
        other = b
    other.router.allowlist = frozenset({20, 21})
    backend.open_session.return_value = listed(backend)
    send, looked = other.poster.send, []

    async def card(stream, topic, *args, **kwargs):
        if other.attaching and not looked:
            looked.append(True)
            last = t.TurnSummary(turn_id="turn1", status=t.TurnStatus.FAILED)
            listed(backend, active_turn_id=None, last_turn=last)
            await detached.recover(b, again=again)
            listed(backend)
        return await send(stream, topic, *args, **kwargs)

    monkeypatch.setattr(other.poster, "send", card)
    try:
        await user_message(other, fake, "@**Test Bot** !attach native", sender=21, topic="new")
        new = other.actors["native"]
        assert looked and b.store.rows("turns", id=turn["id"])[0]["state"] == "superseded"
        assert new.turn_mention() == f"@**{name}|20**" != new.mention()
        opens = {call.args[1].session for call in backend.open_session.await_args_list}
        assert opens == {new.row["id"]}
    finally:
        if other is not b:
            await other.close()


async def test_a_session_detached_after_its_reopen_failed(restarts, looks):
    """The way out that the upgrade's table names (#1798): the topic is in `error`, its turn runs
    on, and somebody sends `!detach`. No recovery looks at it any more, and its actor lives."""
    rig = await restarts("codex")
    sid = await before_the_upgrade(rig)
    rig.server.hold = True
    rig.fake.post_as(OWNER, "@**Test Bot** a long proof", "topic")
    await until_true(lambda: rig.store().rows("turns", state="running"))
    (turn,) = rig.store().rows("turns", state="running")
    await rig.stop()
    runtime = await rig.start()
    await until_true(lambda: rig.store().rows("sessions")[0]["state"] == "error")
    rig.fake.post_as(OWNER, "!detach", "topic")
    await until_true(lambda: rig.store().rows("sessions")[0]["state"] == "detached")
    posts, (actor,) = rig.posts("topic"), runtime.bridges[0].actors.values()
    await looks()
    assert state(rig, turn) == "running" and actor.turn["id"] == turn["id"]
    await rig.server.finish(sid, "THE ANSWER")
    await looks()
    assert state(rig, turn) == "completed" and actor.turn is None and not actor.slot_owned
    assert rig.posts("topic") == posts


@pytest.mark.parametrize("fails", [True, False])
async def test_a_detached_sessions_own_actor_over_a_reconnect(restarts, monkeypatch, looks, fails):
    """Its actor holds the turn's slot, which the connection's end and the recovery leave with it:
    one that fails, until a look finds that the turn has ended; one that opens the thread, until
    the turn's end is heard."""
    monkeypatch.setattr(codex.random, "uniform", lambda low, high: 0.01)  # the reconnect's pause
    rig = await restarts("codex")
    runtime = await rig.start()
    rig.server.hold = True
    rig.fake.post_as(OWNER, "@**Test Bot** a long proof", "topic")
    await until_true(lambda: rig.store().rows("turns", state="running"))
    (turn,) = rig.store().rows("turns", state="running")
    rig.fake.post_as(OWNER, "!detach", "topic")
    await until_true(lambda: rig.store().rows("sessions")[0]["state"] == "detached")
    posts, (actor,) = rig.posts("topic"), runtime.bridges[0].actors.values()
    await recovered(runtime)
    before, sid = dict(runtime.recoveries), actor.row["native_id"]
    left = overloaded(monkeypatch, rig.server, LISTS) if fails else []
    unheard(rig, sid)
    await rig.server.socket.close()
    await until_true(lambda: runtime.recoveries and runtime.recoveries != before)
    await recovered(runtime)
    left.clear()
    assert state(rig, turn) == "running" and actor.slot_owned
    await rig.server.finish(sid, "THE ANSWER")
    await rig.runtime.bridges[0].backend.lookup_session(sid)
    if fails:
        assert state(rig, turn) == "running" and actor.slot_owned  # its end wasn't heard
        await looks()
    await until_true(lambda: actor.turn is None)
    assert state(rig, turn) == "completed" and not actor.slot_owned
    assert rig.posts("topic") == posts


async def test_a_peers_live_session_of_the_thread_is_not_told(bridge):
    """Another bot of the backend has the thread now: the row of this bot's detached session is
    settled, and nothing goes to that bot's session."""
    from types import SimpleNamespace

    from zab.core import detached

    b, fake, backend = bridge
    actor, turn = await detach(b, fake, forget=False)
    b.actors.pop("native")
    actor.row = actor.row | {"id": "theirs", "bot": "peer", "state": "idle"}
    b.peers.append(SimpleNamespace(bot=b.bot, actors={"native": actor}, attaching={}))
    listed(backend, last_turn=t.TurnSummary(turn_id="turn1", status=t.TurnStatus.FAILED))
    await detached.recover(b, again=True)
    assert b.store.rows("turns", id=turn["id"])[0]["state"] == "failed"
    assert actor.turn["state"] == "running" and actor.inbox.empty()
    backend.open_session.assert_not_awaited()
    await actor.close()


async def test_claudes_rows_are_left_to_the_next_start(bridge):
    from zab.core import detached

    b, fake, backend = bridge
    _, turn = await detach(b, fake)
    b.config.backends["codex"].kind = "claude"
    backend.lookup_session.reset_mock()
    await detached.recover(b, again=True)
    assert b.store.rows("turns", id=turn["id"])[0]["state"] == "running"
    backend.lookup_session.assert_not_awaited()
    backend.open_session.assert_not_awaited()


async def test_a_look_that_the_store_fails_is_not_the_last(restarts, monkeypatch, looks, caplog):
    rig = await restarts("codex")
    sid, turn = await left_running(rig)
    left = overloaded(monkeypatch, rig.server, "_thread_resume")
    runtime = await rig.start()
    await recovered(runtime)
    left.clear()
    await rig.server.finish(sid, "THE ANSWER")
    real = runtime.store.rows

    def rows(table, **where):
        if where.get("state") == "detached":
            monkeypatch.setattr(runtime.store, "rows", real)
            raise OSError("disk I/O error")
        return real(table, **where)

    monkeypatch.setattr(runtime.store, "rows", rows)
    await looks()
    assert state(rig, turn) == "running" and "Looking at detached turns failed" in caplog.text
    await looks()
    assert state(rig, turn) == "completed"
