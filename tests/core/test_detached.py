import asyncio
import sqlite3
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from test_bridge import bridge as bridge
from test_bridge import user_message

from zab.backends.codex_rpc import RpcError
from zab.commands.run import Runtime
from zab.core import detached
from zab.core import types as t
from zab.core.session import StopTimeout

pytestmark = pytest.mark.integration


async def detach(bridge, fake, *, forget=True):
    await user_message(bridge, fake, "@**Test Bot** begin")
    actor = bridge.actors["native"]
    turn = dict(actor.turn)
    await user_message(bridge, fake, "!detach")
    if forget:
        await bridge.actors.pop("native").close()
    return actor, turn


def listed(backend, **turn) -> t.SessionInfo:
    """What the list of the thread's turns says of the one asked for (`lookup_session`): by
    default, that it runs."""
    turn = turn or {"active_turn_id": "turn1"}
    info = replace(backend.create_session.return_value, **turn)
    backend.lookup_session.side_effect = lambda sid, turn=None: info
    return info


@pytest.mark.parametrize("state", ["completed", "interrupted", "running", "unavailable"])
async def test_recovery_settles_detached_rows_without_posting(bridge, state):
    b, fake, backend = bridge
    actor, turn = await detach(b, fake)
    backend.lookup_session.reset_mock()
    if state in ("running", "unavailable"):
        backend.open_session.return_value = listed(backend)
    elif state == "completed":
        last = t.TurnSummary(turn_id="turn1", status=t.TurnStatus.COMPLETED)
        listed(backend, last_turn=last)
    if state == "unavailable":
        backend.open_session.side_effect = t.BackendUnavailable("offline")
    messages = dict(fake.messages)
    runtime = Runtime.__new__(Runtime)
    await runtime.finish_recovery(b, [])
    row = b.store.rows("turns", id=turn["id"])[0]
    assert row["state"] == ("running" if state == "unavailable" else state)
    assert (row["ended_at"] is None) == (state in ("running", "unavailable"))
    assert b.store.rows("sessions", id=actor.row["id"])[0]["state"] == "detached"
    assert fake.messages == messages
    # before the open, which only a turn that runs needs, and after it
    reads = [call.args for call in backend.lookup_session.await_args_list]
    assert reads == [("native", "turn1")] * (1 + (state == "running"))
    assert backend.open_session.await_count == (state in ("running", "unavailable"))
    backend.interrupt.assert_not_awaited()
    if state == "running":

        async def events():
            yield t.TurnCompleted(
                session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED
            )

        backend.events = events
        runtime.bridges = [b]
        await runtime.pump("codex", backend)
        assert b.store.rows("turns", id=turn["id"])[0]["state"] == "completed"
        assert fake.messages == messages


async def test_a_detached_turns_refused_reopen_is_named_in_the_log(bridge, caplog):
    """#1646 (§14): the request, the code and Codex's message, as a session's failed reopen."""
    b, fake, backend = bridge
    _, turn = await detach(b, fake)
    refused = RpcError({"code": -32603, "message": "error resuming thread: no"})
    refused.method = "thread/resume"
    backend.open_session.side_effect = refused
    listed(backend)
    await detached.recover(b)
    assert b.store.rows("turns", id=turn["id"])[0]["state"] == "running"
    named = "RpcError method=thread/resume code=-32603: error resuming thread: no"
    assert f"Detached turn recovery failed ({named})" in [r.getMessage() for r in caplog.records]


async def test_damaged_settings_of_a_detached_session_dont_end_the_recovery(bridge, caplog):
    """#1628, Codex on #1739: a turn ran when its session was detached. Its settings, read for the
    query, ended the bot's recovery at each start, before its renames, its new topics cut short, its
    forks and its missed reactions, and `Runtime.close` raised that before it closed a bridge."""
    b, fake, backend = bridge
    actor, turn = await detach(b, fake)
    listed(backend)  # one that has ended is settled without them
    b.store.update("sessions", {"id": actor.row["id"]}, settings_json="{")
    await Runtime.__new__(Runtime).finish_recovery(b, [])
    assert b.store.rows("turns", id=turn["id"])[0]["state"] == "running"
    logged = [r.getMessage() for r in caplog.records]
    assert "Detached turn recovery failed (JSONDecodeError)" in logged


async def test_attach_atomically_retires_the_superseded_turn(bridge):
    b, fake, backend = bridge
    _, turn = await detach(b, fake, forget=False)
    name = b.store.get(f"turn_sender:{turn['id']}")
    backend.open_session.return_value = replace(
        backend.create_session.return_value, active_turn_id="turn1"
    )
    await user_message(b, fake, "@**Test Bot** !attach native", topic="new")
    old = b.store.rows("turns", id=turn["id"])[0]
    current = b.actors["native"].turn
    assert old["state"] == "superseded" and old["ended_at"] is not None
    assert current["state"] == "running" and current["trigger_msg_ids"] == old["trigger_msg_ids"]
    assert len(b.store.rows("turns", state="running")) == 1
    # the name kept with the turn's sender moves with its row, for its mentions (Codex round 2
    # on #1425): the new session's own latest sender has none
    assert name and current["sender_id"] == old["sender_id"] == 20
    assert b.store.get(f"turn_sender:{current['id']}") == name
    assert b.store.get(f"turn_sender:{old['id']}") is None
    assert b.actors["native"].turn_mention() == f"@**{name}|20**" != b.actors["native"].mention()
    # Repair duplicate running rows left by releases before this fix too.
    b.store.update("turns", {"id": old["id"]}, state="running", ended_at=None)
    backend.open_session.reset_mock()
    backend.open_session.side_effect = t.BackendUnavailable("offline")
    await detached.recover(b)
    backend.open_session.assert_not_awaited()
    assert b.store.rows("turns", id=old["id"])[0]["state"] == "superseded"
    assert len(b.store.rows("turns", state="running")) == 1


async def test_detached_actor_recovery_does_not_adopt_a_later_terminal_turn(bridge):
    b, fake, backend = bridge
    actor, turn = await detach(b, fake, forget=False)
    backend.open_session.return_value = replace(
        backend.create_session.return_value, active_turn_id="external"
    )
    messages = dict(fake.messages)
    await detached.recover(b)
    assert b.store.rows("turns", id=turn["id"])[0]["state"] == "interrupted"
    assert actor.turn is None and not actor.slot_owned
    assert fake.messages == messages
    backend.open_session.assert_not_awaited()  # its actor had settled it by then


@pytest.mark.parametrize("live_child", [False, True])
async def test_detached_claude_recovery_preserves_child_and_reaps_verified_orphan(
    bridge, monkeypatch, live_child
):
    b, fake, backend = bridge
    _, turn = await detach(b, fake)
    b.config.backends["codex"].kind = "claude"
    b.config.backends["codex"].binary = "claude"
    b.store.update("turns", {"id": turn["id"]}, pgid=1234)
    backend.open_session.return_value = backend.create_session.return_value
    monkeypatch.setattr(detached, "is_bridge_child", lambda _: live_child)
    reap = AsyncMock()
    monkeypatch.setattr(detached, "reap_claude_turn", reap)
    await detached.recover(b)
    assert b.store.rows("turns", id=turn["id"])[0]["state"] == (
        "running" if live_child else "interrupted"
    )
    assert reap.await_count == (0 if live_child else 1)


async def test_recovery_uses_the_current_peer_owner_settings(bridge):
    import json
    from types import SimpleNamespace

    b, fake, backend = bridge
    actor, turn = await detach(b, fake, forget=False)
    # Another bot owns the resumed native session with newer settings.
    # The old detached row still records the original settings.
    b.actors.pop("native")
    actor.row = actor.row | {"settings_json": json.dumps({"model": "current-owner-model"})}
    b.peers.append(SimpleNamespace(bot=b.bot, actors={"native": actor}, attaching={}))
    listed(backend)

    async def opened(*args):  # and ends before the open has read it
        last = t.TurnSummary(turn_id="turn1", status=t.TurnStatus.COMPLETED)
        return listed(backend, active_turn_id=None, last_turn=last)

    backend.open_session.side_effect = opened
    try:
        await detached.recover(b)
        assert backend.open_session.call_args.args[1].settings.model == "current-owner-model"
        assert b.store.rows("turns", id=turn["id"])[0]["state"] == "completed"
    finally:
        await actor.close()


#: An earlier release's sign-in error, kept whole in `completion:{turn}` (#1382)
DECOY = "Token revoked for zab-decoy-1439@example.org; ?code=D1439DETACHED"


@pytest.mark.parametrize(
    "case",
    [
        "pending", "damaged", "no-row", "running-with-row", "running-damaged", "cut-sweep",
        "rolled-back", "running", "settled", "settled-held", "settled-with-row", "actor-held",
    ],
)  # fmt: skip
async def test_a_detached_sessions_undelivered_answer_is_forgotten_at_start(
    bridge, monkeypatch, case
):
    """#1439: a turn whose answer Zulip refused, `delivery_pending` with its `completion:`
    row, then `!detach`. A start makes no actor for the session, so nothing would read that row
    or the others kept for a retry: `prepare_actors` deletes them, an earlier release's sign-in
    text and a row damaged by hand included, and leaves the turn `delivery_pending`, as before;
    nothing is posted. So for a turn without the row, as the stop's own note leaves when its
    post fails; and for one left `running` with the row by a bridge stopped during the answer's
    first post, whose state `detached.recover` settles (item 8). The mark that the pending note
    went out goes too (`completion_warning:`, item 9); the sender's name kept for a re-attach
    stays (`turn_sender:`). The status message's final edit held back is dropped and its edit
    counts forgotten, never resumed in the detached topic (item 11). A store error within a
    turn's deletes leaves all its rows, which the next start then takes (Codex round 1 on
    #1493), and no call that logs a store's error and goes on runs within them: one after
    SQLite's own rollback would let the rest commit alone (round 2). A settled turn is taken
    where its summary's repeat is still held back (item 17), or where it still has its
    `completion:` row, as an earlier release's recovery left it (item 18). A turn still running
    with no row, a settled turn with neither, and one whose actor this process still holds are
    left as they are."""
    from zab.core.session import SETTLED_KEYS
    from zab.zulip.client import ZulipError

    b, fake, _backend = bridge
    # the bridge stopped during the answer's first post
    cut = case in ("running-with-row", "running-damaged", "cut-sweep", "rolled-back")
    await user_message(b, fake, "@**Test Bot** begin")
    actor = b.actors["native"]
    turn_id = actor.turn["id"]
    original = actor.post

    async def refuse(content, *args):
        if content.startswith("An answer."):
            if cut:
                raise asyncio.CancelledError
            raise ZulipError("SERVER_ERROR", 502)
        return await original(content, *args)

    settled = case.startswith("settled")
    if not settled:
        actor.post = refuse
    error = t.ErrorInfo(kind=t.ErrorKind.OTHER, message="boom")
    completion = t.TurnCompleted(
        session_id="native", turn_id="turn1", status=t.TurnStatus.FAILED,
        final_text="An answer.", error=error,
    )  # fmt: skip
    if cut:
        with pytest.raises(asyncio.CancelledError):
            await actor.event(completion)
    elif case != "running":
        await actor.event(completion)
    actor.post = original
    key = f"completion:{turn_id}"
    if case in ("damaged", "running-damaged"):  # taken by the row's presence, never its value
        with b.store.transaction():
            b.store.db.execute("UPDATE kv SET value=? WHERE key=?", ('{"status": "' + DECOY, key))
    elif case == "pending" or cut:
        earlier = b.store.get(key)
        earlier["error"] = {"kind": "auth", "message": DECOY, "retry_after_s": None, "raw": None}
        b.store.set(key, earlier)
    elif case == "no-row":
        b.store.delete(key)
    elif case == "settled-with-row":
        b.store.set(key, {"status": "failed", "error": {"kind": "auth", "message": DECOY}})
    await user_message(b, fake, "!detach")
    if case != "actor-held":
        await b.actors.pop("native").close()
    before = b.store.rows("turns", id=turn_id)[0]
    messages = dict(fake.messages)
    # a retry's repeat of the status message's final edit, held back for its gap (#806)
    status_id = before["status_message_id"]
    if case not in ("settled", "settled-with-row"):
        b.client.edit_bounds.hold_final(status_id, "A summary held back.")
    finals, counted = dict(b.store.held_finals("bot")), set(b.store.edit_counts("bot"))

    def kept() -> set[str]:
        query = "SELECT key FROM kv WHERE key GLOB ?"
        return {k for (k,) in b.store.db.execute(query, (f"*:{turn_id}",)).fetchall()}

    held = kept()
    if case == "cut-sweep":  # a turn's deletes fail at their last step: none of them stays

        def boom(bot, message_ids):
            raise RuntimeError

        monkeypatch.setattr(b.store, "forget_edit_counts", boom)
        with pytest.raises(RuntimeError):
            b.prepare_actors()
        assert kept() == held and dict(b.store.held_finals("bot")) == finals
        monkeypatch.undo()
    elif case == "rolled-back":  # SQLite rolls back an interrupted write's transaction itself

        def interrupted(bot, message_id):
            b.store.db.rollback()
            raise sqlite3.OperationalError("interrupted")

        monkeypatch.setattr(b.store, "release_final", interrupted)
    b.prepare_actors()
    assert b.store.rows("turns", id=turn_id)[0] == before  # its state, its end time
    assert fake.messages == messages and ("native" in b.actors) == (case == "actor-held")
    unsettled = "running" if cut or case == "running" else "delivery_pending"
    assert before["state"] == ("failed" if settled else unsettled)
    if case in ("running", "settled", "actor-held"):
        assert kept() == held and set(b.store.edit_counts("bot")) == counted
        assert dict(b.store.held_finals("bot")) == finals
        return
    assert (key in held) == (case not in ("no-row", "settled-held"))
    assert (f"answer_parts:{turn_id}" in held) == (not settled)
    assert kept() == held - {f"{prefix}:{turn_id}" for prefix in SETTLED_KEYS}
    # item 9, by name: the pending note's mark goes, the name a re-attach reads stays
    warning = f"completion_warning:{turn_id}"
    assert (warning in held) == (not cut and not settled) and warning not in kept()
    assert settled or f"turn_sender:{turn_id}" in kept()
    # item 11: neither the held final edit, which the start would resume, nor its counts stay
    assert (status_id in finals) == (case != "settled-with-row")
    assert settled or status_id in {mid for mid, *_ in counted}
    assert status_id not in dict(b.client.edit_bounds.held_finals())
    assert status_id not in {mid for mid, *_ in b.store.edit_counts("bot")}
    assert status_id not in b.client.edit_bounds.pending
    assert not b.store.db.execute("SELECT 1 FROM kv WHERE instr(value, ?)", ("D1439",)).fetchall()


async def test_the_sweep_at_a_start_reads_no_turns_snapshot(bridge):
    """The sweep reads every turn of the bot's sessions at each start, before the replay: never
    its `start_snapshot`, which lists the untracked files (Codex on #1630)."""
    b, fake, _backend = bridge
    await detach(b, fake)
    read = set()

    def authorize(action, table, column, *_):
        if action == sqlite3.SQLITE_READ and table == "turns":
            read.add(column)
        return sqlite3.SQLITE_OK

    b.store.db.set_authorizer(authorize)
    detached.forget_undelivered(b)
    b.store.db.set_authorizer(None)
    assert read == {"id", "state", "status_message_id", "session_id"}


async def test_a_start_deletes_the_mark_of_a_detached_sessions_stopped_turn(bridge):
    """#1442: the turn of a stop's note, kept for a restart, is of no use once its session is
    detached: a start deletes the mark, but not while this process holds the session's actor."""
    b, fake, _backend = bridge
    await user_message(b, fake, "@**Test Bot** begin")
    actor = b.actors["native"]
    key = f"unconfirmed_turn:{actor.row['id']}"
    actor.put(StopTimeout("turn1"))
    await actor.inbox.join()
    await user_message(b, fake, "!detach")
    detached.forget_undelivered(b)
    assert b.store.has(key)
    await b.actors.pop("native").close()
    detached.forget_undelivered(b)
    assert not b.store.has(key)


async def test_a_start_deletes_the_pending_marks_of_settled_turns(bridge):
    """#1439 item 16: `completion_warning:{turn}`, which releases before #1439 left on every
    turn whose answer Zulip had refused once, goes at a start, a live session's and a detached
    one's alike. A live session's turn loses the mark alone: the sweep leaves a `completion:` row
    there, which `complete()` deletes as the turn settles. A turn not settled, one whose real
    answer comes after a stop's own note included (#1442), keeps its mark, which keeps a retry
    from posting the note again."""
    b, fake, _backend = bridge
    await user_message(b, fake, "@**Test Bot** begin")
    live = b.actors["native"]
    done = live.turn["id"]
    await live.event(
        t.TurnCompleted(session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED)
    )
    waiting = b.store.insert(
        "turns", session_id=live.row["id"], native_turn_id="turn2", trigger_msg_ids="[]",
        state="delivery_pending", started_at=1.0,
    )  # fmt: skip
    for turn_id in (done, waiting):
        b.store.set(f"completion:{turn_id}", {"status": "completed"})
        b.store.set(f"completion_warning:{turn_id}", True)
    b.prepare_actors()
    assert not b.store.has(f"completion_warning:{done}")
    assert b.store.has(f"completion:{done}") and b.store.has(f"completion:{waiting}")
    assert b.store.get(f"completion_warning:{waiting}") is True

    b.store.update("turns", {"id": waiting}, state="completed")
    b.store.set(f"completion_warning:{done}", True)
    await user_message(b, fake, "!detach")
    b.prepare_actors()  # its actor still held: the marks alone, again
    assert not b.store.has(f"completion_warning:{done}") and b.store.has(f"completion:{done}")
    await b.actors.pop("native").close()
    b.store.set(f"completion_warning:{done}", True)
    b.prepare_actors()
    query = "SELECT key FROM kv WHERE key GLOB 'completion*'"
    assert b.store.db.execute(query).fetchall() == []
