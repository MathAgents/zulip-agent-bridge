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
from zab.core.session import NEEDS_RECOVERY, WAITED, WAITING, Delivery, Reopen, SessionActor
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
    actor.put(("!effort high", None, None, Delivery(mid, 20, "Tester", "!effort high")))
    actor.put(("!stop", None, None, None, "turn0"))  # the 🛑 of a turn that ended meanwhile
    await settle(actor)
    assert len(actor.deferred) == 2 and not world.backend.update_settings.await_count

    actor.put(Reopen())
    await settle(actor)
    assert actor.turn["native_turn_id"] == "turn1" and not actor.deferred
    world.backend.update_settings.assert_awaited_once()
    world.backend.interrupt.assert_not_awaited()
    actor.put(("!stop", None, None, None, "turn1"))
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
        actor.put(("!effort high", None, None, Delivery(mid, 20, "Tester", "!effort high")))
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
    assert [(e[0], e[3].message_id) for e in actor.deferred] == [("!effort high", 7)]
    assert [m["message_id"] for m in world.store.get("deferred:s")] == [7]
    assert {r.getMessage() for r in caplog.records} >= {
        "Held command restore failed: KeyError",
        "Held command dropped: sender not allowed",
    }
    # none kept: the key is deleted, as `save_deferred` does, never a null left to read back
    world.store.set("deferred:t", [{"message_id": 8}])
    assert not (await world.make("t", allowed_senders=frozenset({20}))).deferred
    assert not world.store.rows("kv", key="deferred:t")
