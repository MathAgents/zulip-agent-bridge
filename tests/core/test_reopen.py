"""Reopening inside the actor (SPEC §7.8.1): the snapshot and its recovery are one step."""

import asyncio
import json
import logging
import sqlite3
from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_bridge import bridge as bridge
from test_bridge import user_message

from zab.backends.codex_rpc import RpcError
from zab.commands.run import Runtime
from zab.core import types as t
from zab.core.presentation import NO_MESSAGE
from zab.core.session import (
    ERROR_SHOWN,
    Delivery,
    Reopen,
    SessionActor,
    StopTimeout,
    reopen_failure,
)
from zab.core.store import Store
from zab.render.markdown import MarkdownRenderer
from zab.testing.fake_zulip import FakeZulip
from zab.workspace.local import LocalWorkspace
from zab.zulip.client import ZulipClient, ZulipError
from zab.zulip.poster import Poster

pytestmark = pytest.mark.integration


@pytest.fixture
async def world(tmp_path):
    """Actors of one bot that share a backend, a store and one turn slot."""
    store = Store(tmp_path)
    fake = FakeZulip()
    client = ZulipClient("https://zulip.example", "bot", "decoy", transport=fake.transport)
    await client.register()
    backend = AsyncMock()
    backend.kind = "codex"
    backend.capabilities = t.Capabilities(steer=False, live_attach=False, rename=False)
    backend.start_turn.side_effect = ["turn1", "turn2", "turn3"]
    manager = AsyncMock()
    manager.snapshot.return_value = None
    poster = Poster(client)
    slots = asyncio.Semaphore(1)
    context = t.RenderContext(
        workspace=LocalWorkspace(str(tmp_path)),
        max_message_length=10000,
        max_upload_bytes=100000,
        upload=None,
    )
    actors = []

    async def make(sid, state="idle", **options):
        card = await client.send(1, sid, "**zab session**")
        store.insert(
            "sessions",
            id=sid,
            bot="b",
            backend="c",
            native_id=sid,
            card_message_id=card,
            stream_id=1,
            topic=sid,
            workspace=str(tmp_path),
            workspace_mode="shared",
            repo_root=str(tmp_path),
            settings_json="{}",
            state=state,
            created_at=0,
            updated_at=0,
        )
        actor = SessionActor(
            store.rows("sessions", id=sid)[0],
            store,
            backend,
            poster,
            MarkdownRenderer(),
            manager,
            context,
            slots,
            machine="test",
            resume="codex resume",
            **options,
        )
        actors.append(actor)
        return actor

    yield SimpleNamespace(
        make=make, fake=fake, backend=backend, slots=slots, path=str(tmp_path), store=store
    )
    for actor in actors:
        await actor.close()
    await poster.close()
    await client.close()
    store.close()


def info(world, native, **values):
    return t.SessionInfo(
        native_id=native,
        cwd=world.path,
        settings=t.SessionSettings(),
        resume_hint="resume",
        **values,
    )


async def settle(*actors):
    for actor in actors:
        await actor.inbox.join()
        await asyncio.sleep(0)
        await actor.inbox.join()


async def deliver(actor, world, text):
    mid = await actor.poster.client.send(1, actor.row["topic"], text)
    actor.put(Delivery(mid, 20, "Tester", text))
    await settle(actor)


def warnings_posted(world):
    return [m["content"] for m in world.fake.messages.values() if m["content"].startswith("⚠️")]


async def test_failed_reopen_leaves_only_that_session_in_error(world, caplog):
    bad, good = await world.make("bad"), await world.make("good")

    async def open_session(native, spec):
        if native == "bad":
            raise RuntimeError("missing thread")
        return info(world, native)

    world.backend.open_session.side_effect = open_session
    request = Reopen()
    with caplog.at_level(logging.WARNING, logger="zab.runtime"):
        bad.put(request)
        good.put(request)
        await settle(bad, good)
    assert bad.row["state"] == "error" and not bad.ready
    assert good.row["state"] == "idle" and good.ready
    assert [r.getMessage() for r in caplog.records] == ["Session recovery failed: RuntimeError"]
    assert caplog.records[0].session == "bad"
    assert not warnings_posted(world)  # as before: a log line, no "use !status" post


def test_what_the_log_says_of_a_failed_reopen():
    """#1646 (§11.6, §14): another exception's class alone, never its text; an app-server's
    error on one line, bounded, a key that joining its lines completes redacted too, and a code
    or message that isn't of its type never shown as sent."""
    assert reopen_failure(ValueError("PRIVATE")) == "ValueError"
    error = RpcError({"code": -32603, "message": "a\n\x1b\x00b " + "x" * 5000})
    error.method = "thread/resume"
    line = reopen_failure(error)
    assert line.startswith("RpcError method=thread/resume code=-32603: a b xxx")
    assert len(line) < ERROR_SHOWN + 100
    key = "k3Y" * 10 + "zz"
    assert key not in reopen_failure(RpcError({"code": 1, "message": f"curl -u\nme:{key}"}))
    odd = reopen_failure(RpcError({"code": "PRIVATE", "message": None}))
    assert odd == f"RpcError method=None code=none: {NO_MESSAGE}"
    nested = RpcError({"code": 1, "message": {"detail": f"key={key}"}})  # Codex round 1 on #1649
    assert reopen_failure(nested) == f"RpcError method=None code=1: {NO_MESSAGE}"


REFUSAL = "Codex thread is already loaded with an unverified git identity; restart, then retry"


def last_post(world):
    return list(world.fake.messages.values())[-1]["content"]


async def test_a_refused_session_alone_goes_to_error_and_status_retries_it(world):
    """#306: one thread's refusal is not the backend being down. Only that session goes to
    `error`, the round reopens the others, and `!status` shows the reason and retries."""
    actors = [await world.make(sid) for sid in ("before", "refused", "after")]
    refused = actors[1]
    refusing = True

    async def open_session(native, spec):
        if native == "refused" and refusing:
            raise t.SessionRefused(REFUSAL)
        return info(world, native)

    world.backend.open_session.side_effect = open_session
    request = Reopen()
    for actor in actors:
        actor.ready = False  # restored at startup
        actor.put(request)
    await settle(*actors)
    assert not request.stopped and world.backend.open_session.await_count == 3
    assert actors[0].ready and actors[2].ready and actors[2].row["state"] == "idle"
    assert refused.row["state"] == "error" and not refused.ready

    # Its user is told, and the message is held for the retry (§7.3).
    await deliver(refused, world, "work")
    assert last_post(world) == (
        "⚠️ **Bridge** (not Codex): This session needs recovery; use !status to retry."
    )
    assert not refused.turn and not world.backend.start_turn.await_count

    refused.put(("!status",))
    await settle(refused)
    assert last_post(world).startswith(f"⚠️ Error: {REFUSAL} · recovery attempted")
    assert refused.row["state"] == "error" and not refused.turn

    refusing = False  # its app-server was restarted
    refused.put(("!status",))
    await settle(refused)
    assert refused.ready and refused.turn["native_turn_id"] == "turn1"


async def test_status_reopens_a_backend_down_session_once_its_backend_answers(world):
    """Left backend-down by a round that stopped, a session waits for the next
    BackendStatus(up=True); `!status` reopens it sooner if the backend answers (#306)."""
    actor = await world.make("a")
    world.backend.open_session.side_effect = t.BackendUnavailable("down")
    actor.put(Reopen())
    await settle(actor)
    await deliver(actor, world, "work")
    assert last_post(world) == "⏳ Waiting for a free slot or backend."

    actor.put(("!status",))
    await settle(actor)
    assert "· recovery attempted: backend unavailable" in last_post(world)
    assert actor.row["state"] == "idle" and not actor.ready  # still backend-down, not error

    world.backend.open_session.side_effect = lambda native, spec: info(world, native)
    actor.put(("!status",))
    await settle(actor)
    assert actor.ready and actor.turn["native_turn_id"] == "turn1"


async def test_one_round_for_every_bot_of_a_backend(monkeypatch):
    """Bots that share a backend reopen in one round, so their backend calls take turns as
    the pump's own loop made them (#306); each reconnect is a new round."""
    received = []

    def bridge(backend):
        actor = SimpleNamespace(row={"state": "idle"}, put=received.append)
        metrics = SimpleNamespace(connection=lambda up: None)
        return SimpleNamespace(
            bot=SimpleNamespace(backend=backend),
            client=SimpleNamespace(metrics=metrics),
            actors={"s": actor},
        )

    async def events():
        for _ in range(2):
            yield t.BackendStatus(session_id="", up=True)

    runtime = Runtime.__new__(Runtime)
    runtime.bridges, runtime.recoveries = [bridge("codex"), bridge("claude"), bridge("codex")], {}
    monkeypatch.setattr(runtime, "finish_recovery", AsyncMock())
    await runtime.pump("codex", SimpleNamespace(events=events))
    assert len(received) == 4 and all(isinstance(r, Reopen) for r in received)
    assert received[0] is received[1] and received[2] is received[3]
    assert received[0] is not received[2]


async def test_backend_unavailable_stops_the_round_as_backend_down(world):
    first, rest = await world.make("first"), await world.make("rest")
    await deliver(first, world, "work")
    status = first.turn["status_message_id"]
    world.backend.open_session.side_effect = t.BackendUnavailable("down")
    request = Reopen()
    first.put(request)
    rest.put(request)
    await settle(first, rest)
    world.backend.open_session.assert_awaited_once()  # the rest of the round never asked
    assert request.stopped
    assert not first.ready and not rest.ready
    assert first.row["state"] == "running" and rest.row["state"] == "idle"  # never "error"
    assert "Backend reconnecting" in world.fake.messages[status]["content"]
    assert not warnings_posted(world)

    # The next BackendStatus(up=True) is a new round and reopens everything.
    world.backend.open_session.side_effect = lambda native, spec: info(
        world, native, active_turn_id="turn1" if native == "first" else None
    )
    request = Reopen()
    first.put(request)
    rest.put(request)
    await settle(first, rest)
    assert first.ready and rest.ready
    assert first.row["state"] == "running" and first.turn["native_turn_id"] == "turn1"


async def test_a_round_reopens_one_session_at_a_time(world):
    """As the pump's own loop did: one backend call at a time, never a burst."""
    actors = [await world.make(f"s{i}") for i in range(3)]
    flight = peak = 0

    async def open_session(native, spec):
        nonlocal flight, peak
        flight += 1
        peak = max(peak, flight)
        await asyncio.sleep(0.01)
        flight -= 1
        return info(world, native)

    world.backend.open_session.side_effect = open_session
    request = Reopen()
    for actor in actors:
        actor.put(request)
    await settle(*actors)
    assert world.backend.open_session.await_count == 3 and peak == 1
    assert all(actor.ready for actor in actors)


async def test_a_reopen_that_changes_nothing_writes_nothing(world):
    """#1788: each start wrote every session the VM ever had, a flush of the disk each, in the
    event loop, while the first message waited. By the count of the rows written."""
    actors = [await world.make(f"s{i}") for i in range(3)]
    world.backend.open_session.side_effect = lambda native, spec: info(world, native)
    written = [world.store.db.total_changes]
    for _ in range(2):  # the first writes the settings in full, which the fixture's rows lack
        request = Reopen()
        for actor in actors:
            actor.ready = False
            actor.put(request)
        await settle(*actors)
        written.append(world.store.db.total_changes)
    assert written[1] - written[0] == 3 and written[2] == written[1]
    assert all(actor.ready for actor in actors) and world.backend.open_session.await_count == 6


async def test_a_reopen_repairs_a_row_whose_write_failed(world, monkeypatch):
    """#1788: what is compared is the store's row, never the actor's copy, which `state` changes
    first: after a write that failed (a full disk), the copy says what the reopen would write, and
    the store something else."""
    actor = await world.make("a", state="error")
    settings = t.SessionSettings(model="gpt-x")

    def full(*args, **values):
        raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as patched:
        patched.setattr(world.store, "update", full)
        for values in ({"state": "idle"}, {"settings_json": json.dumps(asdict(settings))}):
            with pytest.raises(sqlite3.OperationalError):
                actor.state(**values)
    (row,) = world.store.rows("sessions", id="a")
    assert actor.row["state"] == "idle" and (row["state"], row["settings_json"]) == ("error", "{}")

    world.backend.open_session.side_effect = lambda native, spec: replace(
        info(world, native), settings=spec.settings
    )
    written = world.store.db.total_changes
    actor.put(Reopen())
    await settle(actor)
    (row,) = world.store.rows("sessions", id="a")
    assert row["state"] == "idle" and row["settings_json"] == actor.row["settings_json"]
    assert json.loads(row["settings_json"])["model"] == "gpt-x"
    assert world.store.db.total_changes - written == 2


async def test_reopen_skips_readonly_and_detached_sessions(world):
    readonly, detached = await world.make("ro", "readonly"), await world.make("gone", "detached")
    request = Reopen()
    readonly.put(request)
    detached.put(request)
    await settle(readonly, detached)
    world.backend.open_session.assert_not_awaited()


async def test_reopen_between_slot_wait_and_begin_keeps_the_slot(world):
    """A reopen can land after the waiter took the slot and queued "begin": the slot is that
    begin's, so recovery of an idle session must not release it under the new turn."""
    actor = await world.make("a")

    async def open_session(native, spec):
        for _ in range(3):
            await asyncio.sleep(0)  # the waiter takes the free slot meanwhile
        return info(world, native)

    world.backend.open_session.side_effect = open_session
    mid = await actor.poster.client.send(1, "a", "hello")
    actor.put(Delivery(mid, 20, "Tester", "hello"))
    actor.put(Reopen())
    await settle(actor)
    assert actor.turn and actor.turn["native_turn_id"] == "turn1"
    assert actor.slot_owned and world.slots.locked()


@pytest.mark.parametrize("free", [1, 2])
async def test_a_turn_taken_up_beside_a_message_that_waits_takes_one_slot(world, free):
    """#1442: a held message waits for a slot, and a reopen takes up a terminal's turn. Both then
    waited for one: of two free at once, one was never given back, and with one, the held
    message's `begin` gave it back and the turn ran without. The turn has one, and each comes
    back, after the held message's own turn."""
    actor = await world.make("a")
    await world.slots.acquire()
    await deliver(actor, world, "work")
    world.backend.open_session.return_value = info(world, "a", active_turn_id="terminal")
    actor.put(Reopen())
    await settle(actor)
    assert actor.turn["native_turn_id"] == "terminal" and not actor.slot_owned
    for _ in range(free):  # other sessions' turns end
        world.slots.release()
    await settle(actor)
    assert actor.slot_owned and world.slots._value == free - 1
    ended = t.TurnCompleted(session_id="a", turn_id="terminal", status=t.TurnStatus.COMPLETED)
    for turn_id, then in (("terminal", "turn1"), ("turn1", None)):
        actor.put(replace(ended, turn_id=turn_id))
        await settle(actor)
        assert (actor.turn and actor.turn["native_turn_id"]) == then
        assert actor.slot_owned == bool(then)
    assert world.slots._value == free


async def test_a_message_waits_again_when_a_turn_before_it_gave_its_slot_back(world):
    """#1442: a terminal's turn starts and ends between a held message's slot and its `begin`.
    Its end gives that slot back, and the message's turn takes another: it ran without one."""
    actor = await world.make("a")
    mid = await actor.poster.client.send(1, "a", "work")
    actor.put(Delivery(mid, 20, "Tester", "work"))
    actor.put(t.TurnStarted(session_id="a", turn_id="terminal"))
    actor.put(t.TurnCompleted(session_id="a", turn_id="terminal", status=t.TurnStatus.COMPLETED))
    await settle(actor)
    assert actor.turn["native_turn_id"] == "turn1"
    assert actor.slot_owned and world.slots.locked()


async def test_a_turn_taken_up_after_the_messages_slot_was_given_back_takes_its_own(world):
    """#1442: as above, and a reopen takes up another turn before the message's `begin`. The slot
    that the message waited for has come and gone, so that turn takes one: it ran without."""
    actor = await world.make("a")
    world.backend.open_session.return_value = info(world, "a", active_turn_id="another")
    mid = await actor.poster.client.send(1, "a", "work")
    actor.put(Delivery(mid, 20, "Tester", "work"))
    actor.put(t.TurnStarted(session_id="a", turn_id="terminal"))
    ended = t.TurnCompleted(session_id="a", turn_id="terminal", status=t.TurnStatus.COMPLETED)
    actor.put(ended)
    actor.put(Reopen())
    await settle(actor)
    assert actor.turn["native_turn_id"] == "another"
    assert actor.slot_owned and world.slots.locked()
    for turn_id, then in (("another", "turn1"), ("turn1", None)):
        actor.put(replace(ended, turn_id=turn_id))
        await settle(actor)
        assert (actor.turn and actor.turn["native_turn_id"]) == then
        assert actor.slot_owned == world.slots.locked() == bool(then)


@pytest.mark.parametrize("how", ["ended", "detached", "note-refused", "note-posted"])
async def test_a_messages_slot_goes_to_the_turn_before_it_unless_that_has_ended(
    world, monkeypatch, how
):
    """#1442, Codex on #1737: a terminal's turn ends while a held message waits for a slot, and
    Zulip refuses its answer. The slot that comes then isn't that turn's, which has ended: other
    sessions have it until the answer is out and the message's turn takes it, or for good after a
    `!detach`. After the note of a stop never confirmed, refused or posted, the turn may run on,
    and has the slot until its own end."""
    stopped = how.startswith("note")
    actor = await world.make("a")
    await world.slots.acquire()
    await deliver(actor, world, "work")
    actor.put(t.TurnStarted(session_id="a", turn_id="terminal"))
    await settle(actor)
    with monkeypatch.context() as patch:
        if how != "note-posted":
            refused = AsyncMock(side_effect=ZulipError("SERVER_ERROR", 502))
            patch.setattr(actor, "post", refused)
        ended = t.TurnCompleted(session_id="a", turn_id="terminal", status=t.TurnStatus.COMPLETED)
        actor.put(StopTimeout("terminal") if stopped else ended)
        await settle(actor)
    assert bool(actor.turn and actor.completion) == (how != "note-posted")
    if how == "detached":
        actor.put(("!detach",))
        await settle(actor)
    world.slots.release()  # another session's turn ends
    await settle(actor)
    assert actor.slot_owned == world.slots.locked() == stopped
    if how == "detached":
        return
    actor.put(ended if stopped else ("!status",))
    await settle(actor)
    assert actor.turn["native_turn_id"] == "turn1" and actor.slot_owned


@pytest.mark.parametrize("ends", ["before", "after", "alone"])
async def test_a_detached_turn_still_waits_for_its_slot(world, ends):
    """#1442, Codex on #1737: a turn that a reopen took up shares a held message's wait for a slot.
    `!detach` drops the message, not the turn, which takes the slot that comes, and gives it back
    at its end, or takes none where it ended before (`ends`). Nor does a terminal's turn that no
    message waited beside (`alone`): it had none to wait for."""
    actor = await world.make("a")
    await world.slots.acquire()
    if ends == "alone":
        actor.put(t.TurnStarted(session_id="a", turn_id="terminal"))
    else:
        await deliver(actor, world, "work")
        world.backend.open_session.return_value = info(world, "a", active_turn_id="terminal")
        actor.put(Reopen())
    actor.put(("!detach",))
    await settle(actor)
    ended = t.TurnCompleted(session_id="a", turn_id="terminal", status=t.TurnStatus.COMPLETED)
    if ends == "before":
        actor.put(ended)
        await settle(actor)
    world.slots.release()  # another session's turn ends
    await settle(actor)
    assert actor.slot_owned == world.slots.locked() == (ends == "after")
    actor.put(ended)
    await settle(actor)
    assert not actor.slot_owned and not world.slots.locked()


async def test_reopen_adopts_a_codex_turn_still_running(world):
    actor = await world.make("a")
    await deliver(actor, world, "work")
    actor.ready = False  # restored at startup: held until the snapshot is applied
    world.backend.open_session.return_value = info(world, "a", active_turn_id="turn1")
    actor.put(Reopen())
    await settle(actor)
    assert actor.ready and actor.row["state"] == "running"
    assert actor.turn["native_turn_id"] == "turn1" and actor.slot_owned


async def test_finish_recovery_waits_for_every_in_actor_snapshot(bridge, monkeypatch):
    b, fake, backend = bridge
    await user_message(b, fake, "@**Test Bot** begin")
    gate = asyncio.Event()

    async def open_session(native, spec):
        await gate.wait()
        return replace(backend.create_session.return_value, active_turn_id="turn1")

    backend.open_session.side_effect = open_session
    order = []
    monkeypatch.setattr(
        "zab.commands.run.detached.recover", AsyncMock(side_effect=lambda _: order.append(1))
    )

    async def events():
        yield t.BackendStatus(session_id="", up=True)

    runtime = Runtime.__new__(Runtime)
    runtime.bridges, runtime.recoveries = [b], {}
    await runtime.pump("codex", SimpleNamespace(events=events))
    recovery = runtime.recoveries[id(b)]
    await asyncio.sleep(0.05)
    assert not recovery.done() and not order  # detached.recover and the rest wait
    gate.set()
    await asyncio.wait_for(recovery, 5)
    assert order == [1]
    assert b.actors["native"].row["state"] == "running"
