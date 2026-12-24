"""The admission gate (SPEC §7.4.1, #996): with it closed the bridge starts no turn, and `zab gate
close` sees every turn admitted before it closed. Through the real `Runtime` on the fake Zulip
(`test_fork.Restarts`), stopped and started again on the same state."""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest
from test_fork import KINDS, OWNER
from test_fork import restarts as restarts

from zab import jobs
from zab.backends.codex import CodexBackend
from zab.commands import gate as gate_cmd
from zab.core import admission, login
from zab.core.admission import Gate
from zab.core.session import GATED, NEEDS_RECOVERY
from zab.core.store import BotLock


@pytest.fixture(autouse=True)
def no_systemd(monkeypatch):
    monkeypatch.setattr(jobs, "present_units", lambda: set())  # no user manager in tests
    monkeypatch.setattr(admission, "POLL_S", 0.1)


async def until(check, what):
    async with asyncio.timeout(30):
        while not check():  # noqa: ASYNC110 - a subprocess and sockets
            await asyncio.sleep(0.05)


async def admitted(gate: Gate) -> bool:
    async with gate.admit() as open_:
        return open_


def stale(gate: Gate) -> None:
    """The gate a run left that died before its stop, older than `STALE_S`."""
    gate.path.touch()
    old = time.time() - admission.STALE_S - 10
    os.utime(gate.path, (old, old))


def test_the_gate_and_its_staleness(tmp_path):
    gate = Gate(tmp_path)
    assert not gate.closed() and not gate.open()
    with gate.closing():
        assert gate.closed()
    assert gate.closed()  # left closed, for the caller to stop the bridge or open it
    later = time.time() + admission.STALE_S + 1
    assert not gate.closed(now=later) and gate.path.exists()  # stale reads open, kept
    assert not gate.closed(now=later, remove=True) and not gate.path.exists()  # removed
    gate.path.touch()
    os.utime(gate.path, (time.time() + admission.STALE_S + 60,) * 2)  # the clock moved back
    assert asyncio.run(admitted(gate)) is True and not gate.path.exists()  # removed there


def test_a_close_between_a_stale_look_and_the_admission_holds(tmp_path):
    """Review of #1060, B1, the reviewer's interleaving: a stale gate; a session's look outside
    the lock (`begin`'s) finds it, and a close runs whole right then, reading no turn. The look
    removed nothing, so the admission after it finds the close's gate and admits nothing."""
    closer, bridge = Gate(tmp_path), Gate(tmp_path)
    stale(closer)
    assert not bridge.closed()  # stale reads open...
    assert closer.path.exists()  # ...and nothing is removed outside the lock
    with closer.closing():
        pass  # the close's read: no turn
    assert asyncio.run(admitted(bridge)) is False and closer.path.exists()


def test_a_gate_an_admission_removes_under_its_lock_is_closed_again(tmp_path):
    """Review of #1060, B1: an admission under way (its shared lock held) removes the gate as
    stale just after the close touched it. Once the close holds the lock, it closes the gate
    again: its read comes after that admission's row, and every admission after it is held."""
    gate, closed = Gate(tmp_path), threading.Event()
    stale(gate)
    fd = gate._lock(fcntl.LOCK_SH)  # the admission

    def close() -> None:
        with Gate(tmp_path).closing(wait_s=10):
            closed.set()

    thread = threading.Thread(target=close)
    thread.start()
    deadline = time.monotonic() + 10
    while time.time() - gate.path.stat().st_mtime > admission.STALE_S:  # the close's touch
        assert time.monotonic() < deadline
        time.sleep(0.01)
    gate.path.unlink()  # the admission, under its lock, removes the gate it read as stale
    assert not closed.is_set()  # the close waits for the admission
    os.close(fd)
    thread.join(10)
    assert closed.is_set() and gate.closed()


def test_a_lock_file_another_user_made_never_blocks_a_turn(tmp_path, monkeypatch):
    """Review of #1060, N3: the lock is taken through a read-only descriptor, and made 0644, so
    a lock file made by another user (here one this user can't write) still admits and closes.
    `zab gate` itself refuses to run as anyone but the owner of the state directory."""
    lock = tmp_path / admission.LOCK
    lock.touch()
    lock.chmod(0o444)
    gate = Gate(tmp_path)
    assert asyncio.run(admitted(gate)) is True
    with gate.closing():
        pass
    assert gate.open()
    config = SimpleNamespace(bridge=SimpleNamespace(state_dir=str(tmp_path)))
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(tmp_path).st_uid + 1)
    with pytest.raises(PermissionError, match="the bridge's user"):
        gate_cmd.close(config)
    assert not gate.path.exists()  # refused: nothing changed


def test_close_waits_for_an_admission_and_gives_up_open(tmp_path):
    """An admission holds the lock shared: the close waits for it, and after its wait opens the
    gate again and raises, so that the bridge never stays gated by a run that gave up."""
    gate = Gate(tmp_path)
    fd = gate._lock(fcntl.LOCK_SH)
    try:
        with pytest.raises(TimeoutError), gate.closing(wait_s=0.2):
            pass
    finally:
        os.close(fd)
    assert not gate.closed()


async def test_a_turn_admitted_before_the_gate_closed_is_seen(restarts, monkeypatch):
    """The close comes while a turn is being started (its `start_turn` under way): it waits for
    the turn's row, and reads it running."""
    rig = await restarts("codex")
    runtime = await rig.start()
    rig.server.hold = True
    started, go = asyncio.Event(), asyncio.Event()
    start_turn = CodexBackend.start_turn

    async def slow(self, *args):
        started.set()
        await go.wait()
        return await start_turn(self, *args)

    monkeypatch.setattr(CodexBackend, "start_turn", slow)
    rig.fake.post_as(OWNER, "@**Test Bot** a long job", "topic")
    await asyncio.wait_for(started.wait(), 30)
    closing = asyncio.create_task(asyncio.to_thread(gate_cmd.close, rig.config))
    await asyncio.sleep(0.3)
    assert not closing.done() and not runtime.store.rows("turns")  # waiting for the admission
    go.set()
    answer = await asyncio.wait_for(closing, 30)
    assert answer["gate"] == "closed" and answer["turns"] == 1 and answer["jobs"] == 0
    assert Gate(runtime.store.state_dir).closed()
    await rig.server.finish(runtime.store.rows("sessions")[0]["native_id"], "DONE")
    await rig.turns(1)
    assert json.loads(json.dumps(answer)) == answer  # what `zab gate close` prints


@pytest.mark.parametrize("kind", KINDS)
async def test_a_message_while_the_gate_is_closed_is_held_through_a_restart_until_it_opens(
    restarts, kind
):
    """No turn starts while the gate is closed: the message is held under one note (⏳). The
    bridge's next start keeps the gate, which isn't stale (Codex round 2): the rollout that
    closed it opens it once it has started the bridge again, and the message runs, its note
    becoming the turn's status message."""
    rig = await restarts(kind)
    runtime = await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await rig.turns(1)
    assert gate_cmd.close(rig.config)["turns"] == 0
    held = rig.fake.post_as(OWNER, "what did I ask you to remember?", "topic")
    await until(lambda: GATED in rig.posts("topic"), "the note")
    later = rig.fake.post_as(OWNER, "and the colour too", "topic")  # after the note (N1)

    def hourglass(message):
        reactions = rig.fake.messages[message["id"]]["reactions"]
        return "hourglass" in {r["emoji_name"] for r in reactions}

    await until(lambda: hourglass(later), "⏳ on the later message")
    await asyncio.sleep(0.5)  # a few of the session's looks at the gate
    sid = runtime.store.rows("sessions")[0]["id"]
    assert len(runtime.store.rows("turns")) == 1 and runtime.store.held(sid)
    # the note is recorded with its text, as any waiting notice is (`waiting_notice`), so that
    # one struck out once nothing waits under it shows what it said
    assert runtime.store.get(f"waiting_text:{sid}") == GATED
    await rig.stop()

    runtime = await rig.start()
    gate = Gate(runtime.store.state_dir)
    await asyncio.sleep(0.5)  # the restarted bridge's recovery, and a few looks at the gate
    assert gate.closed() and len(runtime.store.rows("turns")) == 1  # kept: not stale
    gate.open()  # the rollout's `zab gate open`, once it has started the bridge again
    await rig.turns(2)
    reactions = {r["emoji_name"] for r in rig.fake.messages[held["id"]]["reactions"]}
    assert {"hourglass", "eyes"} <= reactions and GATED not in rig.posts("topic")


async def test_a_start_removes_a_stale_gate_alone(restarts):
    """Codex round 2 on #1060: a gate that isn't stale is kept at a start, since the rollout
    that closed it may still be under way (a crashed bridge restarted between its close and its
    stop); a stale one, whose rollout died, is removed, under the lock."""
    rig = await restarts("claude")
    gate = Gate((await rig.start()).store.state_dir)
    await rig.stop()
    stale(gate)
    await rig.start()
    assert not gate.path.exists()
    await rig.stop()
    gate.path.touch()
    await rig.start()
    assert gate.closed()


def test_a_bot_named_admission_never_blocks_a_turn(tmp_path):
    """Codex round 2 on #1060: a bot's own lock, `<bot>.lock`, is held exclusively while it runs;
    the gate's lock has a name no bot's can have, since bot names have no dot."""
    bot = BotLock(tmp_path, "admission")
    try:
        assert asyncio.run(asyncio.wait_for(admitted(Gate(tmp_path)), 5)) is True
    finally:
        bot.close()


def test_close_needs_a_running_bridge_that_holds_the_mark(tmp_path, monkeypatch, capsys):
    """Codex on #1059: `zab gate close` says the gate is closed only while a bridge that admits
    under it runs, holding its mark (`zab run`, `Gate.mark`). With none, or one of a release
    before the gate, which would admit turns all the same, it opens the gate again and fails."""
    config = SimpleNamespace(bridge=SimpleNamespace(state_dir=str(tmp_path)))
    gate = Gate(tmp_path)
    assert not gate.marked()
    with pytest.raises(gate_cmd.NoGatedBridge):
        gate_cmd.close(config)
    assert not gate.path.exists()
    monkeypatch.setattr(gate_cmd, "load_config", lambda path: config)
    assert gate_cmd.main(["close"]) == 1
    assert json.loads(capsys.readouterr().out) == {"error": "NoGatedBridge"}
    mark = gate.mark()
    try:
        assert gate.marked() and gate_cmd.close(config)["gate"] == "closed" and gate.closed()
    finally:
        os.close(mark)
    assert not gate.marked()


async def test_a_message_zulip_wont_mark_holds_up_neither_the_note_nor_the_others(restarts):
    """Codex round 2 on #1060: ⏳ on a message deleted since fails (Zulip's `BAD_REQUEST`); the
    note is posted all the same, and a later message gets its ⏳."""
    rig = await restarts("claude")
    await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await rig.turns(1)
    gate_cmd.close(rig.config)
    gone = rig.fake.post_as(OWNER, "deleted at once", "topic")
    del rig.fake.messages[gone["id"]]
    await until(lambda: GATED in rig.posts("topic"), "the note")
    later = rig.fake.post_as(OWNER, "and this one", "topic")

    def marked() -> bool:
        reactions = rig.fake.messages[later["id"]]["reactions"]
        return "hourglass" in {r["emoji_name"] for r in reactions}

    await until(marked, "⏳ on the later message")


async def test_a_second_zab_run_leaves_a_closed_gate_closed(restarts):
    """Codex on #1060: a duplicate `zab run` beside the live bridge fails on its bot lock before
    it touches the gate, which stays closed. (A start now keeps a gate that isn't stale anyway:
    `test_a_start_removes_a_stale_gate_alone`.)"""
    from zab.commands.run import Runtime

    rig = await restarts("claude")
    runtime = await rig.start()
    gate_cmd.close(rig.config)
    with pytest.raises(RuntimeError, match="already running"):
        await Runtime(rig.config).start()
    assert Gate(runtime.store.state_dir).closed()


async def test_held_messages_run_once_the_gate_opens(restarts):
    """A rollout that finds the VM busy opens the gate again without a restart: the session's
    next look starts the turn. So does a gate the running bridge finds stale."""
    rig = await restarts("claude")
    runtime = await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await rig.turns(1)
    gate = Gate(runtime.store.state_dir)
    gate_cmd.close(rig.config)
    rig.fake.post_as(OWNER, "and again", "topic")
    await until(lambda: GATED in rig.posts("topic"), "the note")
    assert gate_cmd.main(["open", "--config", "/nonexistent"]) == 1  # no config: an error
    gate.open()
    await rig.turns(2)
    gate_cmd.close(rig.config)
    os.utime(gate.path, (time.time() - admission.STALE_S - 1,) * 2)  # its run died
    rig.fake.post_as(OWNER, "once more", "topic")
    await rig.turns(3)
    assert not gate.path.exists()


async def test_a_turn_the_store_cant_record_is_stopped_under_the_lock(restarts, monkeypatch):
    """Codex round 3 on #1060: `start_turn` took the turn, then its row's insert failed (a full
    disk): the bridge sends the turn's interrupt while it still holds the gate's lock, and before
    any row exists. The interrupt is best effort (SPEC §7.4.1)."""
    rig = await restarts("claude")
    runtime = await rig.start()
    store, backend = runtime.store, runtime.backends["claude"]
    insert, interrupt, seen = store.insert, backend.interrupt, []

    def full(table, **row):
        if table == "turns" and not seen:
            raise sqlite3.OperationalError("database or disk is full")
        return insert(table, **row)

    async def stopped(native_id):
        try:  # the admission's shared lock is still held: a close can't take it now
            os.close(Gate(store.state_dir)._lock(fcntl.LOCK_EX))
            seen.append(("unlocked", len(store.rows("turns"))))
        except BlockingIOError:
            seen.append(("locked", len(store.rows("turns"))))
        await interrupt(native_id)

    monkeypatch.setattr(store, "insert", full)
    monkeypatch.setattr(backend, "interrupt", stopped)
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await until(lambda: seen, "the interrupt")
    assert seen[0] == ("locked", 0)  # no row for it: stopped before a close could read


async def test_clearing_the_queue_strikes_the_gates_note_out(restarts):
    """Codex round 3 on #1060: `!queue clear` with nothing else waiting strikes out the gate's
    note, which promised the cleared prompts would run, and a later turn posts its own status
    instead of taking that note over."""
    rig = await restarts("claude")
    runtime = await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await rig.turns(1)
    gate_cmd.close(rig.config)
    rig.fake.post_as(OWNER, "a prompt the gate holds", "topic")
    await until(lambda: GATED in rig.posts("topic"), "the note")
    rig.fake.post_as(OWNER, "!queue clear", "topic")
    await until(lambda: f"~~{GATED}~~" in rig.posts("topic"), "the note struck out")
    sid = runtime.store.rows("sessions")[0]["id"]
    assert runtime.store.get(f"waiting:{sid}") is None and not runtime.store.held(sid)
    Gate(runtime.store.state_dir).open()
    rig.fake.post_as(OWNER, "a new prompt", "topic")
    await rig.turns(2)
    assert f"~~{GATED}~~" in rig.posts("topic") and GATED not in rig.posts("topic")


async def test_a_note_something_else_rewrote_says_the_gate_again(restarts):
    """Codex round 4 on #1060: a failed reopen rewrites the waiting notice (`NEEDS_RECOVERY`),
    and `!status` recovers the session while the gate is still closed. The gate's next look
    edits the notice back to its own text, by what the notice says now."""
    rig = await restarts("claude")
    runtime = await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await rig.turns(1)
    gate_cmd.close(rig.config)
    rig.fake.post_as(OWNER, "a prompt the gate holds", "topic")
    await until(lambda: GATED in rig.posts("topic"), "the note")
    (actor,) = runtime.bridges[0].actors.values()
    mid, recovery = actor.waiting_message_id, actor.note(NEEDS_RECOVERY)
    actor.waiting_notice(mid, recovery)  # as `reopen` leaves it, recovered since
    rig.fake.messages[mid]["content"] = recovery
    await until(lambda: rig.fake.messages[mid]["content"] == GATED, "the gate's text again")
    assert runtime.store.get(f"waiting_text:{actor.row['id']}") == GATED


async def test_a_gate_that_cant_be_read_keeps_no_slot(restarts, monkeypatch):
    """Codex round 5 on #1060: `begin` holds a slot of its backend when it looks at the gate. A
    look that raises (an I/O error other than a missing file) puts the session in error, as any
    failed operation does, and releases the slot: with one slot, another topic's session still
    starts its turn, where it waited for the slot before."""
    rig = await restarts("claude")
    rig.config.bridge.max_concurrent_turns = 1
    await rig.start()
    look, failed = Gate.closed, []

    def broken(self, *args, **kw):
        if not failed:
            failed.append(True)
            raise OSError(5, "Input/output error")
        return look(self, *args, **kw)

    monkeypatch.setattr(Gate, "closed", broken)
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await until(lambda: failed, "the failed look")
    rig.fake.post_as(OWNER, "@**Test Bot** remember tulip", "other")
    await rig.turns(1, "other")


async def test_the_gates_look_again_never_takes_a_second_slot(restarts, monkeypatch):
    """Codex round 6 on #1060 and its review's B1: the gate's look again, due while another
    prompt's `begin` waits on a slow `start_turn` (after the gate opened, as when a rollout
    skips the VM), runs through the actor's queue, after that `begin`: it never takes a second
    slot, so both are free once the turns end. Slow on purpose: the look is due 1 s after the
    gated message, inside a 2 s start."""
    rig = await restarts("claude")
    rig.config.bridge.max_concurrent_turns = 2
    runtime = await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await rig.turns(1)
    (actor,) = runtime.bridges[0].actors.values()
    monkeypatch.setattr(admission, "POLL_S", 1.0)
    gate_cmd.close(rig.config)
    rig.fake.post_as(OWNER, "a prompt the gate holds", "topic")
    await until(lambda: GATED in rig.posts("topic"), "the note")
    backend = runtime.backends["claude"]
    start = backend.start_turn

    async def slow(*args, **kw):
        await asyncio.sleep(2)
        return await start(*args, **kw)

    monkeypatch.setattr(backend, "start_turn", slow)
    Gate(runtime.store.state_dir).open()
    rig.fake.post_as(OWNER, "and a new one", "topic")
    await rig.turns(2)
    await until(lambda: actor.slots._value == 2 and not actor.slot_owned, "both slots free")
    await asyncio.sleep(1.5)  # a look still due would have run by now
    assert actor.slots._value == 2 and not actor.slot_owned and not actor.turn


class SignIn:
    """A backend's `login` (D24) that asks for a code and waits for it, for the bridge's real
    `!login` flow (#1196): `asked` once its prompt is sent; `calls` counts the sign-ins begun."""

    PROMPT = "Open the sign-in page and paste the code here."

    def __init__(self) -> None:
        self.asked, self.calls = asyncio.Event(), 0

    async def __call__(self, account, send, receive) -> bool:  # set on the class: no self
        self.calls += 1
        await send(self.PROMPT)
        self.asked.set()
        return await receive(30) == "CODE-1196"


def dms(rig) -> list[str]:
    """The bot's DMs, oldest first."""
    return [m["content"] for m in rig.fake.messages.values()
            if m.get("type") == "private" and m["sender_id"] != OWNER]  # fmt: skip


async def test_a_sign_in_under_way_is_in_the_gates_read(restarts, monkeypatch):
    """#1196: a `!login` waiting for its code holds the gate's sign-in mark, so `zab gate close`
    reads it (`sign_in`), and a rollout of idle VMs skips the VM; once it ends, it doesn't."""
    rig = await restarts("codex")
    sign_in = SignIn()
    monkeypatch.setattr(CodexBackend, "login", sign_in)
    runtime = await rig.start()
    rig.fake.post_as(OWNER, "!login")
    await asyncio.wait_for(sign_in.asked.wait(), 30)
    answer = gate_cmd.close(rig.config)
    assert answer["sign_in"] is True and answer["turns"] == 0
    Gate(runtime.store.state_dir).open()  # the rollout skipped the VM: `zab gate open`
    rig.fake.post_as(OWNER, "CODE-1196")
    await until(lambda: "✅ connected" in dms(rig), "the sign-in's end")
    assert gate_cmd.close(rig.config)["sign_in"] is False
    assert "CODE-1196" not in "\n".join(runtime.store.db.iterdump())


async def test_a_login_while_the_gate_is_closed_waits_for_it(restarts, monkeypatch):
    """#1196: a `!login` sent while the gate is closed begins no sign-in, under one note, and
    begins once the gate opens, as a held prompt does. What the owner sends meanwhile, an "ok"
    to the note, isn't taken for its code (Codex and the review of #1214, B1); a command gets
    that the sign-in waits, not to paste a code (N4)."""
    rig = await restarts("codex")
    sign_in = SignIn()
    monkeypatch.setattr(CodexBackend, "login", sign_in)
    runtime = await rig.start()
    gate_cmd.close(rig.config)
    rig.fake.post_as(OWNER, "!login")
    await until(lambda: login.GATED in dms(rig), "the note")
    rig.fake.post_as(OWNER, "ok thanks")
    rig.fake.post_as(OWNER, "!status")
    await until(lambda: login.WAITING in dms(rig), "the waiting answer")
    await asyncio.sleep(0.5)  # a few looks at the gate
    assert sign_in.calls == 0 and dms(rig).count(login.GATED) == 1
    Gate(runtime.store.state_dir).open()
    await asyncio.wait_for(sign_in.asked.wait(), 30)
    rig.fake.post_as(OWNER, "CODE-1196")
    await until(lambda: "✅ connected" in dms(rig), "the sign-in's end")


async def test_a_gated_cancel_after_an_owner_left_the_allowlist_is_a_cancel(restarts, monkeypatch):
    """Codex on #1214: an allowlist refresh that drops a sign-in's owner ends it (`close()`),
    which isn't the bridge's stop: a later gated `!login`, cancelled, is a cancel, not a
    restart."""
    rig = await restarts("codex")
    sign_in = SignIn()
    monkeypatch.setattr(CodexBackend, "login", sign_in)
    runtime = await rig.start()
    await runtime.bridges[0].login.close()  # as `refresh_users` calls it
    gate_cmd.close(rig.config)
    rig.fake.post_as(OWNER, "!login")
    await until(lambda: login.GATED in dms(rig), "the note")
    rig.fake.post_as(OWNER, "!login cancel")
    await until(lambda: "❌ Login failed or cancelled." in dms(rig), "the cancel")
    assert login.RESTARTED not in dms(rig) and sign_in.calls == 0


async def test_a_login_the_gate_held_when_the_bridge_stops_says_to_send_it_again(
    restarts, monkeypatch
):
    """#1196: the rollout stops the bridge while the gate holds the `!login` back: the sign-in
    never began, and the participant is told to send `!login` again, not that it failed."""
    rig = await restarts("codex")
    sign_in = SignIn()
    monkeypatch.setattr(CodexBackend, "login", sign_in)
    await rig.start()
    gate_cmd.close(rig.config)
    rig.fake.post_as(OWNER, "!login")
    await until(lambda: login.GATED in dms(rig), "the note")
    await rig.stop()
    assert dms(rig)[-1] == login.RESTARTED and sign_in.calls == 0
