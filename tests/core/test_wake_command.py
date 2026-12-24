"""A command that reaches a session not yet open in this process waits for its reopen (issue
#1089, SPEC §7.8.1, §7.3): the message that woke the VM, or one sent while the backend
reconnects. `!model`, `!effort` and `!stop` call the backend for the session, which Claude
didn't know before the reopen (`KeyError`, posted as "KeyError; use !status to retry").

The real `Runtime` on the fake Zulip with each real backend, Claude on `fake_claude.py` and
Codex on `FakeAppServer`, stopped and started again on the same state (`Restarts`, from the
`!fork` tests): its catch-up replays the missed messages before the pump's first
`BackendStatus(up)` reopens the sessions, as on a VM woken by a message."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from test_fork import KINDS, OWNER
from test_fork import restarts as restarts  # the fixture
from test_lazy_reopen import recovered, until_true
from test_reopen import deliver, info, settle
from test_reopen import world as world  # the fixture

from zab.backends.claude import ClaudeBackend
from zab.backends.codex import CodexBackend
from zab.core import types as t
from zab.core.commands import NO_TURN, NO_TURN_NOR_SUBAGENT
from zab.core.session import (
    DAMAGED,
    NEEDS_RECOVERY,
    RETRY,
    START_FAILS,
    WAITED,
    WAITING,
    Delivery,
    Reopen,
    SessionActor,
)
from zab.zulip import client as zulip_client

pytestmark = pytest.mark.integration
BACKENDS = {"claude": ClaudeBackend, "codex": CodexBackend}
MODEL = {"claude": "opus", "codex": "gpt-other"}  # a model each fake takes


def spy(
    monkeypatch,
    kind: str,
    calls: list[str],
    *,
    fail: list[Exception] | None = None,
    also: tuple[str, ...] = (),
) -> None:
    """Record the backend's `open_session` and `update_settings` calls in order, and those of
    `also`, the backend's methods or, where it has none of that name, `SessionActor`'s; each
    `open_session` raises the next of `fail`, while any is left."""
    for name in ("open_session", "update_settings", *also):
        cls = BACKENDS[kind] if hasattr(BACKENDS[kind], name) else SessionActor
        original = getattr(cls, name)

        async def recorded(self, *args, _name=name, _original=original, **kwargs):
            calls.append(_name)
            if _name == "open_session" and fail:
                raise fail.pop(0)
            return await _original(self, *args, **kwargs)

        monkeypatch.setattr(cls, name, recorded)


async def first_session(rig, topic="topic") -> None:
    """A session with one turn, then the VM stops (Codex's app-server restarts with it)."""
    await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", topic)
    await rig.turns(1, topic)
    await rig.stop()
    if rig.server:
        rig.server.restart()


def row(rig, topic="topic"):
    return rig.store().rows("sessions", topic=topic)[0]


def reactions(rig, message) -> set[str]:
    return {r["emoji_name"] for r in rig.fake.messages[message["id"]]["reactions"]}


@pytest.mark.parametrize("kind", KINDS)
async def test_model_and_effort_that_wake_the_vm_answer_after_the_reopen(
    restarts, kind, monkeypatch
):
    """Criteria 1 and 4 of #1089: `!effort` and `!model` replayed at startup, before the
    backend's first `BackendStatus(up)`, wait (⏳, under the waiting notice) and reach the
    backend only after the reopen; then they get their normal replies, in order, and the
    notice, which no prompt took over, is struck out. Neither `KeyError` nor ⚠️, not `error`."""
    rig = await restarts(kind)
    await first_session(rig)
    calls: list[str] = []
    spy(monkeypatch, kind, calls)

    effort = rig.fake.post_as(OWNER, "@**Test Bot** !effort high", "topic")  # wakes the VM
    rig.fake.post_as(OWNER, f"@**Test Bot** !model {MODEL[kind]}", "topic")
    runtime = await rig.start()
    await recovered(runtime)
    await until_true(lambda: any(p.startswith("model: ") for p in rig.posts("topic")))

    posts = rig.posts("topic")
    assert not [p for p in posts if "KeyError" in p or "⚠️" in p], posts
    replies = [p for p in posts if p.startswith(("effort: ", "model: "))]
    assert replies[0] == "effort: ` high `" and replies[1].startswith("model: ` ")
    assert WAITED in posts and WAITING not in posts  # struck out, its last edit
    assert "hourglass" in reactions(rig, effort)
    assert calls.index("open_session") < calls.index("update_settings")  # never before it
    session = row(rig)
    assert session["state"] == "idle"
    assert json.loads(session["settings_json"])["effort"] == "high"


@pytest.mark.parametrize("kind", KINDS)
async def test_commands_and_prompts_caught_up_together_keep_their_order(restarts, kind):
    """Criterion 4 of #1089: caught up at startup, `!effort high`, a prompt, `!effort low`
    and a prompt run in that order. The first prompt's turn runs at `high`; the second
    `!effort` waits for that turn to start, not to end, and the prompt sent after it runs
    in a turn of its own, at `low`, where without the order both prompts would have shared
    the first turn."""
    rig = await restarts(kind)
    await first_session(rig)

    for text in ("!effort high", "remember tulip", "!effort low", "and the colour?"):
        rig.fake.post_as(OWNER, f"@**Test Bot** {text}", "topic")
    runtime = await rig.start()
    await rig.turns(3)
    await recovered(runtime)

    if kind == "claude":
        log = [json.loads(x) for x in (rig.tmp / "calls.jsonl").read_text().splitlines()]
        runs = [c["argv"] for c in log if c["stdin"] in ("remember tulip", "and the colour?")]
        efforts = [argv[argv.index("--effort") + 1] for argv in runs]
    else:
        thread = row(rig)["native_id"]
        starts = [r for r in rig.server.requests("turn/start") if r["threadId"] == thread]
        efforts = [r.get("effort") for r in starts[1:]]
    assert efforts == ["high", "low"]
    posts = rig.posts("topic")
    assert [p for p in posts if p.startswith("effort: ")] == ["effort: ` high `", "effort: ` low `"]
    assert not [p for p in posts if "⚠️" in p], posts


@pytest.mark.parametrize("kind", KINDS)
async def test_effort_sent_while_the_backend_reconnects_waits_for_it(restarts, kind, monkeypatch):
    """Criteria 1 and 2 of #1089, mid-run: after `BackendStatus(up=False)` the session isn't
    ready. An `!effort` then waits; a reopen that finds the backend unavailable again leaves
    it waiting under the waiting notice (backend-down, not `error`); the next
    `BackendStatus(up)` reopens the session, and only then does the command reach the
    backend and get its reply. Claude's backend forgets its sessions here, as one restarted
    would, the case that failed before; Codex's keeps its threads."""
    rig = await restarts(kind)
    runtime = await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await rig.turns(1)
    await recovered(runtime)
    backend = runtime.backends[kind]
    actor = runtime.bridges[0].actors[row(rig)["native_id"]]
    calls: list[str] = []
    spy(monkeypatch, kind, calls, fail=[t.BackendUnavailable("still reconnecting")])

    def status(up: bool) -> None:
        event = t.BackendStatus(session_id="", up=up)
        if kind == "claude":
            backend._events.put_nowait(event)
        else:
            backend.queue.put_nowait(event)

    status(False)
    await until_true(lambda: not actor.ready)
    if kind == "claude":
        # as a backend that restarted: without the reopen, `update_settings` raised `KeyError`
        # (and its first turn's model, which takes no effort on the fake, is unknown again)
        backend._sessions.clear()
    rig.fake.post_as(OWNER, "@**Test Bot** !effort high", "topic")
    await until_true(lambda: actor.deferred)
    status(True)  # its reopen finds the backend down again
    await until_true(lambda: calls == ["open_session"])
    await asyncio.wait_for(actor.inbox.join(), 30)
    assert rig.posts("topic")[-1] == WAITING and not actor.ready
    assert row(rig)["state"] == "idle"  # backend-down, not error

    status(True)
    await until_true(lambda: "effort: ` high `" in rig.posts("topic"))
    # struck out after the reply, once the held commands have run (`SessionActor.handle`),
    # and no `recovered` waits for this round's actor (#1172)
    await until_true(lambda: WAITED in rig.posts("topic"))
    assert calls == ["open_session", "open_session", "update_settings"]
    assert not [p for p in rig.posts("topic") if "⚠️" in p or "KeyError" in p]
    assert row(rig)["state"] == "idle"


@pytest.mark.parametrize("kind", KINDS)
async def test_a_failed_reopen_tells_the_waiting_command_what_unblocks_it(
    restarts, kind, monkeypatch
):
    """Criterion 2 of #1089: the reopen of a session whose `!effort` woke the VM fails. The
    waiting notice says the session needs recovery and that `!status` retries it, as for a
    held prompt; no exception's name is posted. `!status` reopens it, and the command runs."""
    rig = await restarts(kind)
    await first_session(rig)
    calls: list[str] = []
    spy(monkeypatch, kind, calls, fail=[RuntimeError("unreadable for the test")])

    rig.fake.post_as(OWNER, "@**Test Bot** !effort high", "topic")
    runtime = await rig.start()
    await recovered(runtime)
    note = f"⚠️ **Bridge** (not {kind.capitalize()}): {NEEDS_RECOVERY}"
    await until_true(lambda: note in rig.posts("topic"))
    posts = rig.posts("topic")
    assert not [p for p in posts if p.startswith("effort: ") or "RuntimeError" in p], posts
    assert row(rig)["state"] == "error" and calls == ["open_session"]

    monkeypatch.setattr(zulip_client, "GAP", 0.2)  # the note's edit was its first
    rig.fake.post_as(OWNER, "@**Test Bot** !status", "topic")
    await until_true(lambda: "effort: ` high `" in rig.posts("topic"))
    assert calls == ["open_session", "open_session", "update_settings"]
    assert row(rig)["state"] == "idle"
    # struck out as it showed, never as the waiting text it no longer showed (review, N6)
    await until_true(lambda: f"~~{note}~~" in rig.posts("topic"))
    assert WAITED not in rig.posts("topic")


@pytest.mark.parametrize("kind", KINDS)
async def test_a_command_held_through_a_restart_runs_after_the_next_reopen(
    restarts, kind, monkeypatch
):
    """Codex round 1 on #1090: a held command is kept in the store, as a held prompt is
    (§7.5). The reopen of a session whose `!effort high` woke the VM fails, with a prompt
    held after it; the bridge restarts before `!status`. The next start's reopen opens the
    session: the command, claimed by the first start and so never read again, runs once,
    and the prompt after it runs at `high`."""
    rig = await restarts(kind)
    await first_session(rig)
    calls: list[str] = []
    spy(monkeypatch, kind, calls, fail=[RuntimeError("unreadable for the test")])

    rig.fake.post_as(OWNER, "@**Test Bot** !effort high", "topic")
    rig.fake.post_as(OWNER, "@**Test Bot** and the colour?", "topic")
    runtime = await rig.start()
    await recovered(runtime)
    await until_true(lambda: any(NEEDS_RECOVERY in p for p in rig.posts("topic")))
    assert row(rig)["state"] == "error" and runtime.store.get(f"deferred:{row(rig)['id']}")
    await rig.stop()
    if rig.server:
        rig.server.restart()

    runtime = await rig.start()
    await rig.turns(2)
    await recovered(runtime)
    posts = rig.posts("topic")
    assert posts.count("effort: ` high `") == 1, posts
    if kind == "claude":
        log = [json.loads(x) for x in (rig.tmp / "calls.jsonl").read_text().splitlines()]
        (argv,) = [c["argv"] for c in log if c["stdin"] == "and the colour?"]
        assert argv[argv.index("--effort") + 1] == "high"
    else:
        thread = row(rig)["native_id"]
        starts = [r for r in rig.server.requests("turn/start") if r["threadId"] == thread]
        assert starts[-1].get("effort") == "high"
    assert row(rig)["state"] == "idle" and not runtime.store.get(f"deferred:{row(rig)['id']}")


@pytest.mark.parametrize("kind", KINDS)
async def test_stop_and_an_invalid_effort_that_wake_the_vm_answer_after_the_reopen(
    restarts, kind, monkeypatch
):
    """Review of #1090, N1: `!stop` replayed at startup waits for the reopen too, as whether a
    turn runs is known only then; with none, it answers as with no turn ("No turn is running",
    Codex after looking for sub-agents). A held `!effort med`, no level of either agent, gets
    the normal refusal after it. No ⚠️, and nothing of either reaches the backend, nor does
    the actor's idle stop run, before `open_session`."""
    rig = await restarts(kind)
    await first_session(rig)
    calls: list[str] = []
    hooks = ("stop_idle", "interrupt") + (("stop_subagents",) if kind == "codex" else ())
    spy(monkeypatch, kind, calls, also=hooks)  # Claude has no sub-agent stop (§7.7)

    rig.fake.post_as(OWNER, "@**Test Bot** !stop", "topic")
    rig.fake.post_as(OWNER, "@**Test Bot** !effort med", "topic")
    runtime = await rig.start()
    await recovered(runtime)
    await until_true(lambda: any(p.startswith("Unknown effort") for p in rig.posts("topic")))

    posts = rig.posts("topic")
    stopped = NO_TURN if kind == "claude" else NO_TURN_NOR_SUBAGENT
    refusal = next(p for p in posts if p.startswith("Unknown effort"))
    assert posts.index(stopped) < posts.index(refusal) and "` med `" in refusal
    assert not [p for p in posts if "⚠️" in p or "KeyError" in p], posts
    assert calls[0] == "open_session" and "interrupt" not in calls
    assert calls.index("stop_idle") < calls.index("update_settings")
    if kind == "codex":
        assert calls.index("open_session") < calls.index("stop_subagents")
    assert row(rig)["state"] == "idle"


@pytest.mark.parametrize("kind", KINDS)
async def test_a_prompt_and_a_stop_sent_during_the_reopen_run_in_order(restarts, kind, monkeypatch):
    """#1646 (its note's item 14; §7.8.1): the bridge restarts, and a prompt, then `!stop`, arrive
    while the session's reopen waits for the backend. The prompt's turn begins, and the
    `!stop` interrupts it: not "No turn is running", with the turn then left to its end."""
    rig = await restarts(kind)
    await first_session(rig)
    asked, answer = asyncio.Event(), asyncio.Event()
    original = BACKENDS[kind].open_session

    async def slow(self, *args):
        asked.set()
        await answer.wait()
        return await original(self, *args)

    monkeypatch.setattr(BACKENDS[kind], "open_session", slow)
    calls: list[str] = []
    spy(monkeypatch, kind, calls, also=("start_turn", "interrupt", "stop_idle"))
    if rig.server:
        rig.server.hold = True  # the turn runs until it is stopped
    else:
        monkeypatch.setenv("ZAB_FAKE_CLAUDE_HANG", "1")

    runtime = await rig.start()
    (actor,) = runtime.bridges[0].actors.values()
    await asyncio.wait_for(asked.wait(), 30)
    rig.fake.post_as(OWNER, "@**Test Bot** a long job", "topic")
    stop = rig.fake.post_as(OWNER, "@**Test Bot** !stop", "topic")
    await until_true(lambda: actor.inbox.qsize() >= 2)
    answer.set()
    await until_true(lambda: {"interrupt", "stop_idle"} & set(calls))
    assert calls == ["open_session", "start_turn", "interrupt"]
    await rig.turns(2)
    await recovered(runtime)
    assert max(rig.ended("topic"), key=lambda r: r["id"])["state"] == "interrupted"
    posts = rig.posts("topic")
    assert not [p for p in posts if p.startswith("No turn is running") or "⚠️" in p], posts
    assert "hourglass" in reactions(rig, stop) and row(rig)["state"] == "idle"
    assert not runtime.store.get(f"deferred:{row(rig)['id']}")


async def test_an_early_command_with_no_prompt_before_it_runs_at_once(world):
    """Of the commands that came before the session was open, one with no prompt sent before it,
    or whose prompt's turn already runs, isn't held after the reopen: no ⏳, no notice. One
    sent live, to an open session, is taken as before: a prompt that waits for a slot doesn't
    hold it."""
    actor = await world.make("s")
    world.backend.open_session.side_effect = lambda native, spec: info(world, native)
    world.backend.capabilities = t.Capabilities(steer=False, live_attach=False, rename=False)

    async def command(text):
        mid = await actor.poster.client.send(1, "s", text)
        actor.put((text, Delivery(mid, 20, "Tester", text)))
        return mid

    actor.ready = False
    actor.put(Reopen())
    stop = await command("!stop")  # queued behind the reopen
    late = await actor.poster.client.send(1, "s", "a prompt sent after it")
    actor.put(Delivery(late, 20, "Tester", "a prompt sent after it"))
    await settle(actor)
    contents = [m["content"] for m in world.fake.messages.values()]
    assert NO_TURN in contents and not world.fake.messages[stop].get("reactions")
    assert not [c for c in contents if WAITING in c] and not actor.deferred
    assert actor.turn["native_turn_id"] == "turn1"

    other = await world.make("t")  # the one slot is taken: its prompt waits
    await deliver(other, world, "work")
    mid = await other.poster.client.send(1, "t", "!stop")
    other.put(("!stop", Delivery(mid, 20, "Tester", "!stop")))
    await settle(other)
    assert not other.deferred
    assert [m["content"] for m in world.fake.messages.values()].count(NO_TURN) == 2


async def test_a_stop_for_an_ended_turn_never_stops_the_turn_after_it(world):
    """Review of #1090, N2: a 🛑 is for the turn whose status message it is on. After a
    reconnect, a prompt held, an `!effort` held after it and the 🛑 of a turn that ended
    meanwhile: at the reopen the prompt's turn begins, the `!effort` runs, and the 🛑's
    `!stop`, for the ended turn, is dropped instead of stopping the new one. A 🛑 of the
    turn that runs stops it."""
    actor = await world.make("s")
    world.backend.open_session.side_effect = lambda native, spec: info(world, native)
    world.backend.update_settings.side_effect = lambda native, settings: settings
    actor.ready = False  # the backend reconnects
    await deliver(actor, world, "work")
    mid = await actor.poster.client.send(1, "s", "!effort high")
    actor.put(("!effort high", Delivery(mid, 20, "Tester", "!effort high")))
    actor.put(("!stop", None, "turn0"))  # the 🛑 of a turn that ended meanwhile
    await settle(actor)
    assert len(actor.deferred) == 2 and not world.backend.update_settings.await_count

    actor.put(Reopen())
    await settle(actor)
    assert actor.turn["native_turn_id"] == "turn1" and not actor.deferred
    world.backend.update_settings.assert_awaited_once()
    world.backend.interrupt.assert_not_awaited()
    actor.put(("!stop", None, "turn1"))
    await settle(actor)
    world.backend.interrupt.assert_awaited_once_with("s")


async def test_a_held_command_that_fails_or_meets_a_turn_still_ends_its_notice(world):
    """Review of #1090, N6: the waiting notice a held command posted is struck out once it
    has run, also when it raised (its own warning follows) and when the reopen found a turn
    running, which has a status message of its own."""
    notices = []
    for sid, active in (("raises", None), ("beside", "external")):
        actor = await world.make(sid)
        actor.ready = False
        mid = await actor.poster.client.send(1, sid, "!effort high")
        actor.put(("!effort high", Delivery(mid, 20, "Tester", "!effort high")))
        await settle(actor)
        notices.append(actor.waiting_message_id)
        assert world.fake.messages[notices[-1]]["content"] == WAITING
        world.backend.open_session.side_effect = lambda native, spec, active=active: info(
            world, native, active_turn_id=active
        )
        world.backend.update_settings.side_effect = (
            RuntimeError("for the test") if active is None else (lambda native, s: s)
        )
        actor.put(Reopen())
        await settle(actor)
        assert world.fake.messages[notices[-1]]["content"] == WAITED, sid
        assert actor.waiting_message_id is None
    assert any("RuntimeError; use !status" in m["content"] for m in world.fake.messages.values())


async def test_held_commands_restore_from_their_fields_and_allowed_senders_only(world, caplog):
    """Review of #1090, N3: a held command the store keeps is restored from its named fields,
    as a pending delivery is, and only from an allowed sender. An entry with an unknown key
    restores; one missing a field, or from a sender no longer allowed, is dropped with a log
    line, and the actor starts."""
    good = {"message_id": 7, "sender_id": 20, "sender": "Tester", "text": "!effort high",
            "quiet": False, "first": True, "report": False, "added_later": 1}  # fmt: skip
    world.store.set("deferred:s", [good, {"message_id": 8, "sender_id": 20},
                                   dict(good, message_id=9, sender_id=99)])  # fmt: skip
    actor = await world.make("s", allowed_senders=frozenset({20}))
    assert [(e[0], e[1].message_id) for e in actor.deferred] == [("!effort high", 7)]
    assert [m["message_id"] for m in world.store.get("deferred:s")] == [7]
    assert {r.getMessage() for r in caplog.records} >= {
        "Held command restore failed: KeyError",
        "Held command dropped: sender not allowed",
    }
    # none kept: the key is deleted, as `save_deferred` does, never a null left to read back
    world.store.set("deferred:t", [{"message_id": 8}])
    assert not (await world.make("t", allowed_senders=frozenset({20}))).deferred
    assert not world.store.rows("kv", key="deferred:t")


async def hold(actor, world, text, **options) -> None:
    mid = await actor.poster.client.send(1, actor.row["topic"], text)
    actor.put((text, Delivery(mid, 20, "Tester", text, **options)))
    await settle(actor)


async def test_each_command_held_in_error_gets_the_line_that_unblocks_it(world):
    """#1646: after a failed reopen the first command got the needs-recovery line and the next
    one ⏳ alone, with nothing to come. Each gets the line now, unmentioned or not, and a 🛑's
    `!stop`; the earlier line is struck out, so one stands, which the recovery strikes out."""
    actor = await world.make("s")
    world.backend.update_settings.side_effect = lambda native, settings: settings
    world.backend.open_session.side_effect = RuntimeError("for the test")
    actor.put(Reopen())
    await settle(actor)
    line = f"⚠️ **Bridge** (not Codex): {NEEDS_RECOVERY}"

    def shown() -> list[str]:
        posts = [m["content"] for m in world.fake.messages.values()]
        return [p for p in posts if NEEDS_RECOVERY in p]

    await hold(actor, world, "!model gpt-other")
    assert shown() == [line]
    await hold(actor, world, "!effort high")
    assert shown() == [f"~~{line}~~", line]
    assert list(world.fake.messages.values())[-1]["content"] == line  # below the command
    await hold(actor, world, "!effort low", quiet=True)
    actor.put(("!stop", None, "turn0"))
    await settle(actor)
    assert shown() == [f"~~{line}~~"] * 3 + [line]
    # a prompt still gets it once (§7.3)
    await deliver(actor, world, "and the colour?")
    assert len(shown()) == 4 and len(actor.deferred) == 4


async def test_each_line_of_a_damaged_session_names_its_way_out(world, monkeypatch):
    """#1628 (the review of #1754, N5): the line that a message gets in `error`, the one that a
    command gets, and that of an operation that fails there."""
    line = NEEDS_RECOVERY.replace(RETRY, DAMAGED)
    actor = await world.make("s")
    actor.state(settings_json="{", state="error")
    await deliver(actor, world, "and the colour?")
    assert line in world.fake.messages[actor.waiting_message_id]["content"]
    actor.ready = False
    await hold(actor, world, "!model gpt-other")
    assert list(world.fake.messages.values())[-1]["content"].endswith(line)
    monkeypatch.setattr(actor, "command", AsyncMock(side_effect=KeyError("for the test")))
    await hold(actor, world, "!queue")
    assert f"KeyError; {DAMAGED}." in list(world.fake.messages.values())[-1]["content"]


async def test_the_line_a_stop_reaction_got_ends_at_a_recovery_after_a_restart(world, monkeypatch):
    """Codex round 2 on #1649: a 🛑's `!stop` gets the needs-recovery line, and a restart
    doesn't keep the command. The recovery strikes the line out all the same."""
    monkeypatch.setattr(zulip_client, "GAP", 0)
    actor = await world.make("s")
    world.backend.open_session.side_effect = RuntimeError("for the test")
    actor.put(Reopen())
    actor.put(("!stop", None, "turn0"))
    await settle(actor)
    mid = actor.waiting_message_id
    line = world.fake.messages[mid]["content"]
    assert NEEDS_RECOVERY in line and world.store.get("waiting:s") == mid
    actor.deferred.clear()  # as the next start restores them: the store has none
    assert not world.store.get("deferred:s")
    world.backend.open_session.side_effect = lambda native, spec: info(world, native)
    actor.put(Reopen())
    await settle(actor)
    assert world.fake.messages[mid]["content"] == f"~~{line}~~"
    assert actor.waiting_message_id is None and actor.row["state"] == "idle"


async def test_a_recovery_leaves_the_line_to_the_commands_that_wait_under_it(world, monkeypatch):
    """The review of #1649, N1: `recover` strikes out only a line nothing waits under. With a
    command held, the line stands until the command has run, which then strikes it out."""
    monkeypatch.setattr(zulip_client, "GAP", 0)
    actor = await world.make("s")
    order: list[str] = []
    strike = actor.strike

    async def struck(message_id, text):
        order.append("struck")
        await strike(message_id, text)

    def update(native, settings):
        order.append("ran")
        return settings

    actor.strike = struck
    world.backend.update_settings.side_effect = update
    world.backend.open_session.side_effect = RuntimeError("for the test")
    actor.put(Reopen())
    await settle(actor)
    await hold(actor, world, "!effort high")
    world.backend.open_session.side_effect = lambda native, spec: info(world, native)
    actor.put(Reopen())
    await settle(actor)
    assert order == ["ran", "struck"]


async def test_status_runs_every_command_held_in_error(world, monkeypatch):
    """#1646: `!status` reopens the session, both held commands run, in order, and no line that
    asks for a recovery stands."""
    monkeypatch.setattr(zulip_client, "GAP", 0)
    actor = await world.make("s")
    world.backend.update_settings.side_effect = lambda native, settings: settings
    world.backend.open_session.side_effect = RuntimeError("for the test")
    actor.put(Reopen())
    await settle(actor)
    await hold(actor, world, "!effort high")
    await hold(actor, world, "!effort low")
    world.backend.open_session.side_effect = lambda native, spec: info(world, native)
    await hold(actor, world, "!status")
    efforts = [c.args[1].effort for c in world.backend.update_settings.await_args_list]
    assert efforts == ["high", "low"] and not actor.deferred
    lines = [m["content"] for m in world.fake.messages.values() if NEEDS_RECOVERY in m["content"]]
    assert len(lines) == 2 and all(p.startswith("~~") for p in lines)


@pytest.mark.parametrize(
    "error, said",
    [
        (RuntimeError("for the test"), "RuntimeError; use !status to retry."),
        (t.SessionRefused("It would ask."), "It would ask."),  # #1520's, at the turn's start
    ],
    ids=["fails", "refused"],
)
async def test_a_command_behind_a_turn_that_cant_start_is_told_what_frees_it(
    world, monkeypatch, error, said
):
    """#1646: the session is open, and the turn of a held message fails to start, at each `!status`
    too. A command sent before the reopen waits behind that message, and each later one behind
    it: the failure's line, and each command's, said to use `!status` alone, which frees none.
    They name `!queue clear` now, after which the commands run, in order. Not while it is the
    reopen that fails, which only `!status` tries, or one of the commands."""
    monkeypatch.setattr(zulip_client, "GAP", 0)
    actor = await world.make("s")
    world.backend.open_session.side_effect = RuntimeError("for the test")
    world.backend.start_turn.side_effect = error

    async def answer(command) -> str:
        await hold(actor, world, command)
        return list(world.fake.messages.values())[-1]["content"]

    actor.ready = False
    await deliver(actor, world, "work")
    actor.put(Reopen())
    await settle(actor)
    marker = "⚠️ **Bridge** (not Codex): "
    assert await answer("!effort high") == marker + NEEDS_RECOVERY
    await deliver(actor, world, "more")  # after the command: `!queue clear` drops it too
    world.backend.open_session.side_effect = lambda native, spec: info(world, native)
    failed = f"{marker}{said}{START_FAILS}"
    assert [await answer("!status") for _ in range(2)] == [failed] * 2
    line = marker + NEEDS_RECOVERY + START_FAILS
    assert [await answer(command) for command in ("!effort low", "!stop")] == [line] * 2
    assert len(actor.deferred) == 3 and not world.backend.update_settings.await_count
    settings = t.SessionSettings(effort="low")
    world.backend.update_settings.side_effect = [RuntimeError("for the test"), settings]
    before = set(world.fake.messages)
    await hold(actor, world, "!queue clear")
    posts = [m["content"] for mid, m in world.fake.messages.items() if mid not in before]
    fails = f"{marker}RuntimeError; use !status to retry."
    assert posts[1:] == ["Queue cleared.", fails, "effort: ` low `", NO_TURN]
    assert not world.store.held("s")
    await hold(actor, world, "!status")  # the session's own error ends, and the line with it
    assert actor.row["state"] == "idle"
    assert not [m for m in world.fake.messages.values() if m["content"] == line]


async def test_a_stop_reaction_behind_a_reopen_leaves_a_held_message_its_turn(world):
    """#1646: a 🛑 queued behind the reopen has no message to compare with those held: it is taken
    as before, the held message's turn begins, and the session isn't left in `error`."""
    actor = await world.make("s")
    world.backend.open_session.side_effect = lambda native, spec: info(world, native)
    actor.ready = False
    await deliver(actor, world, "work")
    actor.put(Reopen())
    actor.put(("!stop", None, "turn0"))  # the 🛑 of a turn that ended meanwhile
    await settle(actor)
    assert actor.row["state"] == "running" and actor.turn["native_turn_id"] == "turn1"
    world.backend.interrupt.assert_not_awaited()
    assert not [m for m in world.fake.messages.values() if "⚠️" in m["content"]]
