import asyncio
import time
from dataclasses import dataclass, replace
from itertools import pairwise
from unittest.mock import AsyncMock

import pytest

from zab.core import types as t
from zab.core.session import PAUSED, Delivery, SessionActor, StopTimeout
from zab.core.store import Store
from zab.render.markdown import MarkdownRenderer
from zab.testing.fake_clock import FrozenClock
from zab.testing.fake_zulip import FakeZulip
from zab.workspace.local import LocalWorkspace
from zab.zulip.client import GAP, MAX_EDITS, ZulipClient, ZulipError
from zab.zulip.poster import Poster

pytestmark = pytest.mark.integration


@pytest.fixture
async def actor(tmp_path):
    store = Store(tmp_path)
    fake = FakeZulip()
    client = ZulipClient("https://zulip.example", "bot", "decoy", transport=fake.transport)
    await client.register()
    card = await client.send(1, "topic", "**zab session**")
    store.insert(
        "sessions",
        id="s",
        bot="b",
        backend="c",
        native_id="native",
        card_message_id=card,
        stream_id=1,
        topic="topic",
        workspace=str(tmp_path),
        workspace_mode="shared",
        repo_root=str(tmp_path),
        settings_json="{}",
        state="idle",
        created_at=0,
        updated_at=0,
    )
    backend = AsyncMock()
    backend.capabilities = t.Capabilities(steer=False, live_attach=True, rename=True)
    backend.start_turn.side_effect = ["turn1", "turn2", "turn3"]
    manager = AsyncMock()
    manager.snapshot.return_value = None
    poster = Poster(client)
    ctx = t.RenderContext(
        workspace=LocalWorkspace(str(tmp_path)),
        max_message_length=10000,
        max_upload_bytes=100000,
        upload=None,
    )
    instance = SessionActor(
        store.rows("sessions")[0],
        store,
        backend,
        poster,
        MarkdownRenderer(),
        manager,
        ctx,
        asyncio.Semaphore(1),
        machine="test",
        resume="codex resume",
    )
    yield instance, fake, backend
    await instance.close()
    await poster.close()
    await client.close()
    store.close()


async def send(actor, fake, text):
    mid = await actor.poster.client.send(1, "topic", text)
    actor.put(Delivery(mid, 20, "Tester", text))
    # Synchronize through queue barriers, including the slot-acquisition task.
    await actor.inbox.join()
    await asyncio.sleep(0)
    await actor.inbox.join()
    return mid


async def until(condition, seconds=5.0):
    for _ in range(int(seconds / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    assert condition()


async def test_hold_complete_and_resume_one_coalesced_turn(actor):
    a, fake, backend = actor
    await send(a, fake, "first")
    assert a.row["state"] == "running"
    await send(a, fake, "second")
    await send(a, fake, "third")
    assert len(a.store.held("s")) == 2
    a.put(
        t.TurnCompleted(
            session_id="native",
            turn_id="turn1",
            status=t.TurnStatus.COMPLETED,
            final_text="answer @**all**",
        )
    )
    await a.inbox.join()
    await asyncio.sleep(0)
    await a.inbox.join()
    assert backend.start_turn.await_count == 2
    assert "second" in backend.start_turn.call_args.args[1].text
    assert "third" in backend.start_turn.call_args.args[1].text
    assert a.turn["native_turn_id"] == "turn2"
    assert any("`@\u200b**all**`" in m["content"] for m in fake.messages.values())
    assert a.store.rows("turns", native_turn_id="turn1")[0]["final_message_ids"]


async def test_replayed_message_with_existing_reaction_still_starts(actor):
    # A restart replays a held message that already got its 👀 before the bridge died.
    a, fake, backend = actor
    mid = await a.poster.client.send(1, "topic", "replayed")
    await a.react(mid, "eyes")
    a.put(Delivery(mid, 20, "Tester", "replayed"))
    await a.inbox.join()
    await asyncio.sleep(0)
    await a.inbox.join()
    assert a.row["state"] == "running"
    assert backend.start_turn.await_count == 1
    assert not any(m["content"].startswith("⚠️") for m in fake.messages.values())
    assert len(fake.messages[mid]["reactions"]) == 1


async def test_other_reaction_errors_still_raise(actor):
    a, _, _ = actor
    with pytest.raises(ZulipError):
        await a.react(999, "eyes")


async def test_a_stop_keeps_held_and_deduplicates_completion(actor):
    a, fake, backend = actor
    await send(a, fake, "first")
    await send(a, fake, "later")
    a.put(("!stop",))
    await a.inbox.join()
    backend.interrupt.assert_awaited_once_with("native")
    assert len(a.store.held("s")) == 1
    event = t.TurnCompleted(
        session_id="native", turn_id="turn1", status=t.TurnStatus.INTERRUPTED, final_text="stopped"
    )
    await a.complete(event, drain=False)
    await a.complete(event, drain=False)
    assert sum(m["content"] == "stopped" for m in fake.messages.values()) == 1


async def test_failed_start_keeps_held(actor):
    a, fake, backend = actor
    backend.start_turn.side_effect = t.BackendUnavailable("offline")
    await send(a, fake, "retry me")
    assert len(a.store.held("s")) == 1
    assert a.turn is None
    assert not a.slot_owned


async def test_recovery_finishes_unposted_turn_once(actor):
    from zab.core.recovery import recover

    a, fake, _backend = actor
    await send(a, fake, "first")
    info = t.SessionInfo(
        native_id="native",
        cwd=a.row["workspace"],
        settings=t.SessionSettings(),
        resume_hint="resume",
        last_turn=t.TurnSummary(
            turn_id="turn1", status=t.TurnStatus.COMPLETED, final_text="recovered answer"
        ),
    )
    await recover(a, info)
    await recover(a, info)
    assert sum(m["content"] == "recovered answer" for m in fake.messages.values()) == 1
    assert a.row["state"] == "idle"
    assert not a.store.rows("turns", state="running")


@pytest.mark.parametrize(
    "failure", ["render", "status", "post", "all_posts", "diff", "render_diff", "card"]
)
async def test_completion_failures_finalize_and_release_slot(actor, failure, caplog):
    a, fake, _backend = actor
    await send(a, fake, "first")
    error = ValueError("private output must not be logged or posted")
    if failure == "render":
        a.renderer.render_agent_text = AsyncMock(side_effect=error)
    elif failure in ("status", "card"):
        setattr(a, failure, AsyncMock(side_effect=error))
    elif failure in ("post", "all_posts"):
        original = a.post
        attempts = 0

        async def post(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1 or failure == "all_posts":
                raise error
            return await original(*args, **kwargs)

        a.post = post
    else:
        a.turn["start_snapshot"] = '{"ref":"before"}'
        if failure == "diff":
            a.manager.diff.side_effect = error
        else:
            a.manager.diff.return_value = t.DiffResult(
                files_changed=1, insertions=1, deletions=0, patch="+x", stat="1 file"
            )
            a.renderer.render_diff = AsyncMock(side_effect=error)
    event = t.TurnCompleted(
        session_id="native",
        turn_id="turn1",
        status=t.TurnStatus.COMPLETED,
        final_text="final answer",
    )
    await a.complete(event, drain=False)
    await a.complete(event, drain=False)
    pending = failure in ("status", "all_posts")
    assert bool(a.turn) is pending and bool(a.completion) is pending
    assert not a.slot_owned and not a.slots.locked()
    expected = "delivery_pending" if pending else "completed"
    assert a.store.rows("turns", native_turn_id="turn1")[0]["state"] == expected
    transcript = "\n".join(m["content"] for m in fake.messages.values())
    assert "private output" not in transcript + caplog.text
    if failure in ("diff", "render_diff"):  # each marked as the bridge's (#677)
        assert a.note("No diff available for this turn.") in transcript
        assert "final answer" in transcript
    elif failure == "render":
        assert a.note("Unable to format this answer. View it in the terminal.") in transcript
    elif failure in ("status", "post"):
        assert a.note("Answer delivery is pending; use !status to retry.") in transcript
    assert "ValueError" in caplog.text


async def test_cancelled_completion_releases_slot(actor):
    a, fake, _ = actor
    await send(a, fake, "first")
    started = asyncio.Event()

    async def render(*args):
        started.set()
        await asyncio.Event().wait()

    a.renderer.render_agent_text = render
    task = asyncio.create_task(
        a.complete(
            t.TurnCompleted(session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED)
        )
    )
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert a.turn is not None and not a.slot_owned
    assert not a.slots.locked()
    assert a.store.rows("turns", native_turn_id="turn1")[0]["state"] == "running"


async def test_stale_stop_timeout_cannot_finish_new_turn(actor):
    from zab.core.session import StopTimeout

    a, fake, _backend = actor
    await send(a, fake, "first")
    await a.command("!stop")
    old_timer = a.stop_timer
    await a.command("!stop")
    await asyncio.sleep(0)
    assert old_timer.cancelled()
    a.put(StopTimeout("old-turn"))
    await a.inbox.join()
    assert a.turn["native_turn_id"] == "turn1"


async def test_slot_acquisition_does_not_replace_external_turn(actor):
    a, fake, backend = actor
    await a.slots.acquire()
    await send(a, fake, "held while waiting")
    assert a.turn is None
    await a.event(t.TurnStarted(session_id="native", turn_id="external"))
    a.slots.release()
    await asyncio.sleep(0)
    await a.inbox.join()
    backend.start_turn.assert_not_awaited()
    assert a.turn["native_turn_id"] == "external"
    assert len(a.store.held("s")) == 1


async def test_recovery_adopts_newer_terminal_turn_before_draining(actor):
    from zab.core.recovery import recover

    a, fake, backend = actor
    await send(a, fake, "first")
    await send(a, fake, "held")
    info = t.SessionInfo(
        native_id="native",
        cwd=a.row["workspace"],
        settings=t.SessionSettings(),
        resume_hint="resume",
        active_turn_id="terminal-new",
        last_turn=t.TurnSummary(
            turn_id="turn1", status=t.TurnStatus.COMPLETED, final_text="old final"
        ),
    )
    await recover(a, info)
    await asyncio.sleep(0)
    await a.inbox.join()
    assert a.turn["native_turn_id"] == "terminal-new"
    assert len(a.store.held("s")) == 1
    assert backend.start_turn.await_count == 1


async def test_restored_actor_holds_input_until_backend_summary(actor):
    from zab.core.recovery import recover

    a, fake, backend = actor
    a.ready = False
    await send(a, fake, "during reconnect")
    backend.start_turn.assert_not_awaited()
    assert len(a.store.held("s")) == 1
    await recover(
        a,
        t.SessionInfo(
            native_id="native",
            cwd=a.row["workspace"],
            settings=t.SessionSettings(),
            resume_hint="resume",
        ),
    )
    await asyncio.sleep(0)
    await a.inbox.join()
    backend.start_turn.assert_awaited_once()


async def test_public_move_completion_releases_slot_without_posting(actor):
    a, fake, _backend = actor
    await send(a, fake, "first")
    a.state(state="readonly", stream_id=2)
    before = len(fake.requests)
    await a.status()
    await a.command("!stop")
    await a.event(
        t.TurnCompleted(
            session_id="native",
            turn_id="turn1",
            status=t.TurnStatus.COMPLETED,
            final_text="private answer",
        )
    )
    assert a.row["state"] == "readonly"
    assert a.turn is None and not a.slot_owned
    assert len(fake.requests) == before


async def test_terminal_turn_resets_actions_and_settings_persist(actor):
    import json

    a, _fake, backend = actor
    a.actions["old"] = t.ItemInfo(
        item_id="old", kind=t.ItemKind.COMMAND, title="old command", status=t.ItemStatus.COMPLETED
    )
    await a.event(t.TurnStarted(session_id="native", turn_id="terminal"))
    assert not a.actions
    await a.command("!model")
    backend.update_settings.assert_not_awaited()
    backend.update_settings.side_effect = lambda sid, settings: settings
    await a.command("!model chosen-model")
    assert json.loads(a.row["settings_json"])["model"] == "chosen-model"
    assert (
        json.loads(a.store.rows("sessions", id="s")[0]["settings_json"])["model"] == "chosen-model"
    )


async def test_public_move_during_start_cannot_reactivate_session(actor):
    a, fake, backend = actor

    async def start(*args):
        a.state(state="readonly", stream_id=2)
        return "raced"

    backend.start_turn.side_effect = start
    await send(a, fake, "first")
    assert a.row["state"] == "readonly"
    assert all(m["stream_id"] == 1 for m in fake.messages.values())
    await a.event(
        t.TurnCompleted(session_id="native", turn_id="raced", status=t.TurnStatus.COMPLETED)
    )
    assert not a.slot_owned


async def test_disconnected_steer_keeps_input_durably(actor):
    a, _, backend = actor
    a.react = AsyncMock()
    await a.deliver(Delivery(10, 20, "User", "first"))
    await asyncio.sleep(0)
    await a.inbox.join()
    backend.capabilities = t.Capabilities(steer=True, live_attach=True, rename=True)
    backend.steer.side_effect = t.BackendUnavailable("offline")
    with pytest.raises(t.BackendUnavailable):
        await a.deliver(Delivery(11, 20, "User", "keep this"))
    assert [m["content"] for m in a.store.held("s")] == ["keep this"]
    assert not a.ready


async def test_identical_completion_edits_each_new_status(actor, monkeypatch):
    a, fake, _ = actor
    a.react = AsyncMock()
    monkeypatch.setattr("zab.core.session.view.status", lambda *args, **kwargs: "✅ Completed")
    for mid, tid in [(10, "turn1"), (11, "turn2")]:
        await a.deliver(Delivery(mid, 20, "User", "hello"))
        await asyncio.sleep(0)
        await a.inbox.join()
        status_id = a.turn["status_message_id"]
        await a.complete(
            t.TurnCompleted(
                session_id="native", turn_id=tid, status=t.TurnStatus.COMPLETED, final_text="done"
            )
        )
        assert fake.messages[status_id]["content"] == "✅ Completed"


async def test_stop_timeout_probes_active_turn_without_starting_held_input(actor):
    from zab.core.session import StopTimeout

    a, fake, backend = actor
    await send(a, fake, "first")
    await send(a, fake, "held")
    a.put(StopTimeout("turn1"))
    await a.inbox.join()
    assert a.row["state"] == "error" and not a.turn
    assert a.slot_owned and a.slots.locked()
    a.schedule()
    assert a.waiter is None
    backend.open_session.return_value = t.SessionInfo(
        native_id="native",
        cwd=a.row["workspace"],
        settings=t.SessionSettings(),
        resume_hint="resume",
        active_turn_id="turn1",
    )
    await a.command("!status")
    assert a.turn["native_turn_id"] == "turn1"
    assert len(a.store.held("s")) == 1
    backend.start_turn.assert_awaited_once()

    await a.complete(
        t.TurnCompleted(
            session_id="native",
            turn_id="turn1",
            status=t.TurnStatus.COMPLETED,
            final_text="AFTER_TIMEOUT",
        ),
        drain=False,
    )
    assert sum(m["content"] == "AFTER_TIMEOUT" for m in fake.messages.values()) == 1


async def test_terminal_turn_records_snapshot_for_final_diff(actor):
    import json

    a, _, _ = actor
    a.manager.snapshot.return_value = t.Snapshot(ref="before-terminal")
    a.manager.diff.return_value = t.DiffResult(
        files_changed=0, insertions=0, deletions=0, patch="", stat=""
    )
    await a.event(t.TurnStarted(session_id="native", turn_id="terminal"))
    assert json.loads(a.turn["start_snapshot"])["ref"] == "before-terminal"
    await a.complete(
        t.TurnCompleted(session_id="native", turn_id="terminal", status=t.TurnStatus.COMPLETED)
    )
    assert a.manager.diff.call_args.args[1].ref == "before-terminal"


async def test_the_final_answer_is_rendered_with_the_files_the_turn_touched(actor):
    """Issue #36 (Drew, Sun 16:30): the diff is computed before the answer is rendered, so its
    file references can prefer the files this turn touched (SPEC §11.3); posted after it."""
    a, fake, _ = actor
    await send(a, fake, "first")
    a.turn["start_snapshot"] = '{"ref":"before"}'
    a.manager.diff.return_value = t.DiffResult(
        files_changed=1,
        insertions=1,
        deletions=0,
        patch="+x",
        stat="1 file",
        changed=("README.md",),
        new_untracked=("fermat/README.md",),
    )
    seen = []
    render = a.renderer.render_agent_text

    async def spy(text, ctx):
        seen.append(ctx.turn_files)
        return await render(text, ctx)

    a.renderer.render_agent_text = spy
    await a.complete(
        t.TurnCompleted(
            session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED, final_text="ok"
        ),
        drain=False,
    )
    assert seen == [frozenset({"README.md", "fermat/README.md"})]
    assert a.manager.diff.await_count == 1  # once, for the links and the diff message
    assert a.context.turn_files is None  # only this answer, never later renders


@pytest.mark.parametrize("enabled", [True, False])
async def test_the_answer_and_diff_share_one_lazy_snapshot(actor, enabled):
    """rc6 (SPEC §10.7, Drew on #36 Mon 04:01): with refserve_url set, the answer and its diff
    get one provider; the snapshot is published on first use only, once, under
    "<session id>/<turn row>" for the server's owner, and linked at {url}/{repo}/{sha}. #1596:
    the provider is seeded with the files the diff message links, so that the answer, which
    asks first, gets the one commit that holds both sets; a later message's paths don't
    publish again."""
    a, fake, _ = actor
    await send(a, fake, "first")
    a.refserve_url = "https://files.mathagents.org/" if enabled else ""
    a.turn["start_snapshot"] = '{"ref":"before"}'
    files = (
        t.DiffFile(path="report/index.html", status="new", insertions=1, deletions=0),
        t.DiffFile(path="gone.txt", status="deleted"),  # neither linked by the diff
        t.DiffFile(path=".env", hidden=True),
    )
    a.manager.diff.return_value = t.DiffResult(
        files_changed=3, insertions=1, deletions=0, patch="+x", stat="3 files", files=files
    )
    a.manager.publish_snapshot.return_value = t.SnapshotRef(sha="d" * 40, repo="alice")
    top = await a.context.workspace.realpath(a.context.workspace.root)
    seen, got = [], []
    render_text, render_diff = a.renderer.render_agent_text, a.renderer.render_diff

    async def spy_text(text, ctx):
        seen.append(("answer", ctx.snapshot))
        if ctx.snapshot is not None:
            assert a.manager.publish_snapshot.await_count == 0  # nothing before first use
            got.extend([await ctx.snapshot([f"{top}/notes.md"]), await ctx.snapshot([f"{top}/x"])])
        return await render_text(text, ctx)

    async def spy_diff(diff, ctx):
        seen.append(("diff", ctx.snapshot))
        if ctx.snapshot is not None:
            got.append(await ctx.snapshot([f"{top}/report/index.html"]))
        return await render_diff(diff, ctx)

    a.renderer.render_agent_text, a.renderer.render_diff = spy_text, spy_diff
    await a.complete(
        t.TurnCompleted(
            session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED, final_text="ok"
        ),
        drain=False,
    )
    if enabled:
        expected = t.PublishedSnapshot(
            sha="d" * 40, url="https://files.mathagents.org/alice/" + "d" * 40
        )
        assert got == [expected] * 3 and seen[0][1] is seen[1][1]  # one provider per turn
        assert a.manager.publish_snapshot.await_count == 1  # one snapshot, one push
        call = a.manager.publish_snapshot.call_args
        assert call.args[1] == f"{a.row['id']}/{a.store.rows('turns')[0]['id']}"
        both = (f"{top}/report/index.html", f"{top}/notes.md")  # the diff's, then the answer's
        assert call.kwargs == {"github_owner": "MathAgents", "linked": both}
    else:
        assert seen == [("answer", None), ("diff", None)]
        a.manager.publish_snapshot.assert_not_awaited()
    assert a.context.snapshot is None  # only this answer


async def test_a_turn_that_links_nothing_publishes_nothing(actor):
    """ "what is 2+2" → "4" leaves no trace on GitHub (Drew): the provider is never awaited."""
    a, fake, _ = actor
    await send(a, fake, "first")
    a.refserve_url = "https://files.mathagents.org"
    await a.complete(
        t.TurnCompleted(
            session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED, final_text="4"
        ),
        drain=False,
    )
    a.manager.publish_snapshot.assert_not_awaited()


async def test_a_failing_or_absent_snapshot_renders_as_without_one(actor):
    a, fake, _ = actor
    await send(a, fake, "first")
    a.refserve_url = "https://files.mathagents.org"
    a.manager.publish_snapshot.side_effect = [RuntimeError("boom"), None]
    first, second = a.snapshot_provider([]), a.snapshot_provider([])
    assert await first(["/x"]) is None and await first(["/y"]) is None  # memoized, a failure too
    assert await second(["/x"]) is None  # None from the manager: no snapshot either
    assert a.manager.publish_snapshot.await_count == 2


async def test_recovered_turn_reserves_busy_slot_without_blocking_completion(actor):
    from zab.core.recovery import recover
    from zab.core.session import StopTimeout

    a, fake, _ = actor
    await send(a, fake, "first")
    a.put(StopTimeout("turn1"))
    await a.inbox.join()
    # Reproduce an older persisted timeout while another session has the slot.
    a.release()
    await a.slots.acquire()
    info = t.SessionInfo(
        native_id="native",
        cwd=a.row["workspace"],
        settings=t.SessionSettings(),
        resume_hint="resume",
        active_turn_id="turn1",
    )
    await asyncio.wait_for(recover(a, info), 1)
    assert a.slot_reservation and not a.slot_owned
    a.slots.release()
    await asyncio.sleep(0)
    assert a.slot_owned and a.slots.locked()
    await a.complete(
        t.TurnCompleted(session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED),
        drain=False,
    )
    assert not a.slot_owned and not a.slots.locked()


@pytest.mark.parametrize("state", ["error", "readonly", "detached"])
async def test_late_stop_completion_releases_retained_slot_without_probe(actor, state):
    from zab.core.session import StopTimeout

    a, fake, _ = actor
    await send(a, fake, "first")
    a.put(StopTimeout("turn1"))
    await a.inbox.join()
    assert a.slot_owned and not a.turn
    a.state(state=state)
    before = len(fake.messages)
    a.put(
        t.TurnCompleted(
            session_id="native",
            turn_id="turn1",
            status=t.TurnStatus.COMPLETED,
            final_text="LATE_DONE",
        )
    )
    await a.inbox.join()
    assert not a.slot_owned and not a.slots.locked()
    assert a.unconfirmed_turn is None and a.turn is None
    if state == "error":
        assert sum(m["content"] == "LATE_DONE" for m in fake.messages.values()) == 1
    else:
        assert len(fake.messages) == before


async def test_claude_pgid_and_session_id_survive_core_events(actor):
    from zab.core.creation import CONTEXT
    from zab.core.recovery import session_spec

    a, fake, _ = actor
    await send(a, fake, "first")
    a.resume = "claude --resume native"
    await a.event(t.TurnStarted(session_id="native", turn_id="turn1", pgid=12345))
    assert a.store.rows("turns", native_turn_id="turn1")[0]["pgid"] == 12345
    await a.event(t.SessionChanged(session_id="native", new_session_id="changed"))
    assert a.store.rows("sessions", id="s")[0]["native_id"] == "changed"
    assert a.resume == "claude --resume changed"
    assert session_spec(a).context_prompt == CONTEXT


async def test_claude_restart_edits_original_status_instead_of_posting_notice(actor, monkeypatch):
    from zab.core import processes
    from zab.core.recovery import recover

    a, fake, backend = actor
    backend.kind = "claude"
    backend.config.binary = "/isolated/claude"
    await send(a, fake, "first")
    a.turn["pgid"] = 12345
    status_id = a.turn["status_message_id"]
    messages_before = set(fake.messages)
    reaper = AsyncMock()
    monkeypatch.setattr(processes, "reap_claude_turn", reaper)
    await recover(
        a,
        t.SessionInfo(
            native_id="native",
            cwd=a.row["workspace"],
            settings=t.SessionSettings(),
            resume_hint="claude --resume native",
        ),
    )
    reaper.assert_awaited_once_with(12345, "native", "/isolated/claude")
    assert a.turn is None and not a.slot_owned
    assert fake.messages[status_id]["content"] == (
        "⏹ interrupted by bridge restart; send a message to continue"
    )
    assert set(fake.messages) == messages_before
    assert a.store.rows("turns", native_turn_id="turn1")[0]["state"] == "interrupted"


async def test_attachments_are_saved_and_passed_on_start_and_steer(actor):
    from pathlib import Path

    from zab.workspace.manager import LocalWorkspaceManager

    a, fake, backend = actor
    a.manager = LocalWorkspaceManager()
    a.manager.snapshot = AsyncMock(return_value=None)
    fake.uploads["1/ab/plot.png"] = (b"png decoy", "image/png")
    fake.uploads["1/ab/report:2026.csv"] = (b"x,y\n1,2\n", "text/csv")
    await send(
        a,
        fake,
        "read [plot](/user_uploads/1/ab/plot.png) and [data](/user_uploads/1/ab/report%3A2026.csv)",
    )
    supplied = backend.start_turn.call_args.args[1]
    assert [file.mime_type for file in supplied.attachments] == ["image/png", "text/csv"]
    assert all(
        "/.zab/inbox/" in file.path and file.path in supplied.text for file in supplied.attachments
    )
    assert await asyncio.to_thread(Path(supplied.attachments[1].path).read_bytes) == b"x,y\n1,2\n"
    from zab.backends.codex import CodexBackend

    assert CodexBackend._input(supplied)[1] == {
        "type": "localImage",
        "path": supplied.attachments[0].path,
    }
    backend.capabilities = t.Capabilities(steer=True, live_attach=True, rename=True)
    await send(a, fake, "also [csv](/user_uploads/1/ab/report%3A2026.csv)")
    assert backend.steer.call_args.args[2].attachments[0].mime_type == "text/csv"


async def test_held_attachment_cache_survives_retry_without_redownload(actor):
    from zab.core.attachments import load_attachments
    from zab.workspace.manager import LocalWorkspaceManager

    a, fake, _ = actor
    a.manager = LocalWorkspaceManager()
    fake.uploads["1/a/x.csv"] = (b"x\n", "text/csv")
    a.store.hold("s", 100, "Tester", "[csv](/user_uploads/1/a/x.csv)")
    first = await load_attachments(a, [100])
    fake.uploads.clear()
    second = await load_attachments(a, [100])
    assert first == second
    assert sum(r[1] == "user_uploads/1/a/x.csv" for r in fake.requests) == 1


@pytest.mark.parametrize("failure", ["deleted", "oversized"])
async def test_rejected_attachment_does_not_block_later_input(actor, failure):
    from dataclasses import replace

    a, fake, backend = actor
    if failure == "oversized":
        fake.uploads["1/a/file.csv"] = (b"too large", "text/csv")
        a.context = replace(a.context, max_upload_bytes=2)
    await send(a, fake, "read [file](/user_uploads/1/a/file.csv)")
    assert backend.start_turn.await_count == 1
    assert not backend.start_turn.call_args.args[1].attachments
    assert not a.store.held("s")
    rejected = a.note("An attachment was rejected (")  # marked as the bridge's (#677)
    assert any(m["content"].startswith(rejected) for m in fake.messages.values())
    await send(a, fake, "next prompt")
    a.put(
        t.TurnCompleted(
            session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED, final_text="done"
        )
    )
    await a.inbox.join()
    await asyncio.sleep(0)
    await a.inbox.join()
    assert backend.start_turn.await_count == 2
    assert backend.start_turn.call_args.args[1].text == "next prompt"


async def test_rejection_notice_retries_without_fetching_rejected_file(actor):
    from zab.core.attachments import load_attachments

    a, fake, _ = actor
    a.store.hold("s", 100, "Tester", "[file](/user_uploads/1/a/deleted.csv)")
    post = a.post
    a.post = AsyncMock(side_effect=RuntimeError("temporary posting failure"))
    with pytest.raises(RuntimeError):
        await load_attachments(a, [100])
    a.post = post
    assert await load_attachments(a, [100]) == []
    assert await load_attachments(a, [100]) == []
    assert sum(r[1] == "user_uploads/1/a/deleted.csv" for r in fake.requests) == 1
    assert sum("attachment was rejected" in m["content"] for m in fake.messages.values()) == 1


async def test_transient_download_error_remains_retryable(actor):
    import httpx

    from zab.core.attachments import load_attachments
    from zab.workspace.manager import LocalWorkspaceManager

    a, fake, _ = actor
    a.manager = LocalWorkspaceManager()
    fake.uploads["1/a/file.csv"] = (b"data", "text/csv")
    a.store.hold("s", 100, "Tester", "[file](/user_uploads/1/a/file.csv)")
    download = a.poster.client.download
    a.poster.client.download = AsyncMock(side_effect=httpx.ReadTimeout("transient"))
    with pytest.raises(httpx.ReadTimeout):
        await load_attachments(a, [100])
    a.poster.client.download = download
    assert len(await load_attachments(a, [100])) == 1
    assert not any("attachment was rejected" in m["content"] for m in fake.messages.values())


@pytest.mark.parametrize(
    ("render_fails_on_retry", "parts_kept"),
    [(False, True), (True, True), (True, False)],
    ids=["renders", "render-fails", "render-fails-no-parts-kept"],
)
async def test_partial_delivery_survives_restart_without_duplicate_parts(
    actor, render_fails_on_retry, parts_kept
):
    """A restart's retry posts what is left of the answer, once. Since #1385 it posts the parts
    the first render kept, without rendering again, so a renderer that fails then holds
    nothing back. A turn left pending by a release that kept no parts (`answer_parts:`) is
    rendered again, as it was: a render that fails keeps it pending until one succeeds."""
    from zab.core.recovery import recover
    from zab.zulip.client import ZulipError

    a, fake, backend = actor
    await send(a, fake, "first")
    a.renderer.render_agent_text = AsyncMock(return_value=["part one", "part two"])
    original = a.post

    async def fail_second(content, *args):
        if content == "part two":
            raise ZulipError("SERVER_ERROR", 500)
        return await original(content, *args)

    a.post = fail_second
    await a.complete(
        t.TurnCompleted(
            session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED, final_text="answer"
        )
    )
    assert a.store.rows("turns", native_turn_id="turn1")[0]["state"] == "delivery_pending"
    assert not a.slot_owned
    turn_id = a.turn["id"]
    assert a.store.get(f"answer_parts:{turn_id}")["parts"] == ["part one", "part two"]
    if not parts_kept:
        a.store.delete(f"answer_parts:{turn_id}")
    await a.close()
    restored = SessionActor(
        a.row.copy(),
        a.store,
        backend,
        a.poster,
        a.renderer,
        a.manager,
        a.context,
        a.slots,
        machine="test",
        resume="resume",
    )
    try:
        if render_fails_on_retry:
            restored.renderer.render_agent_text.side_effect = ValueError("render failure")
            await restored.complete(restored.completion)
            turn = a.store.rows("turns", native_turn_id="turn1")[0]
            if parts_kept:  # no render: delivered
                assert turn["state"] == "completed" and restored.turn is None
                assert sum(m["content"] == "part two" for m in fake.messages.values()) == 1
                assert a.store.get(f"answer_parts:{turn_id}") is None
                return
            assert turn["state"] == "delivery_pending"
            assert a.store.get(f"completion:{turn['id']}")["final_text"] == "answer"
            assert not restored.slot_owned
            assert (
                sum("Answer delivery is pending" in m["content"] for m in fake.messages.values())
                == 1
            )
            restored.renderer.render_agent_text.side_effect = None
        await recover(
            restored,
            t.SessionInfo(
                native_id="native",
                cwd=a.row["workspace"],
                settings=t.SessionSettings(),
                resume_hint="resume",
            ),
        )
        assert restored.turn is None and restored.completion is None
        assert sum(m["content"] == "part one" for m in fake.messages.values()) == 1
        assert sum(m["content"] == "part two" for m in fake.messages.values()) == 1
    finally:
        await restored.close()


async def test_cancellation_during_fallback_preserves_recovery(actor):
    a, fake, _ = actor
    await send(a, fake, "first")
    fallback = asyncio.Event()

    async def post(content, *args):
        if content == "answer":
            raise OSError("offline")
        fallback.set()
        await asyncio.Event().wait()

    a.post = post
    task = asyncio.create_task(
        a.complete(
            t.TurnCompleted(
                session_id="native",
                turn_id="turn1",
                status=t.TurnStatus.COMPLETED,
                final_text="answer",
            )
        )
    )
    await fallback.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not a.slot_owned and not a.slots.locked()
    turn = a.store.rows("turns", native_turn_id="turn1")[0]
    assert turn["state"] == "running"
    assert a.store.get(f"completion:{turn['id']}")["final_text"] == "answer"


async def test_status_recovers_own_live_claude_child_without_reaping(actor, monkeypatch):
    from zab.core import processes

    a, fake, backend = actor
    backend.kind = "claude"
    await send(a, fake, "first")
    a.turn["pgid"] = 12345
    a.state(state="error")
    backend.open_session.return_value = t.SessionInfo(
        native_id="native",
        cwd=a.row["workspace"],
        settings=t.SessionSettings(),
        resume_hint="resume",
    )
    monkeypatch.setattr(processes, "is_bridge_child", lambda pgid: pgid == 12345)
    reaper = AsyncMock()
    monkeypatch.setattr(processes, "reap_claude_turn", reaper)
    a.put(("!status",))
    await a.inbox.join()
    reaper.assert_not_called()
    assert a.turn and a.turn["native_turn_id"] == "turn1"
    assert a.row["state"] == "running" and a.slot_owned
    assert not any("interrupted by bridge restart" in m["content"] for m in fake.messages.values())


async def test_restart_reaps_changed_session_using_launch_time_id(actor, monkeypatch):
    from zab.core import processes
    from zab.core.recovery import recover

    a, fake, backend = actor
    backend.kind = "claude"
    backend.config.binary = "/isolated/claude"
    backend.start_turn.side_effect = ["native:turn1"]
    await send(a, fake, "first")
    await a.event(t.TurnStarted(session_id="native", turn_id="native:turn1", pgid=12345))
    await a.event(t.SessionChanged(session_id="native", new_session_id="changed"))
    await a.close()
    restored = SessionActor(
        a.store.rows("sessions", id="s")[0],
        a.store,
        backend,
        a.poster,
        a.renderer,
        a.manager,
        a.context,
        a.slots,
        machine="test",
        resume="resume",
    )
    reaper = AsyncMock()
    monkeypatch.setattr(processes, "is_bridge_child", lambda _: False)
    monkeypatch.setattr(processes, "reap_claude_turn", reaper)
    try:
        await recover(
            restored,
            t.SessionInfo(
                native_id="changed",
                cwd=a.row["workspace"],
                settings=t.SessionSettings(),
                resume_hint="claude --resume changed",
            ),
        )
        reaper.assert_awaited_once_with(12345, "native", "/isolated/claude")
        assert restored.turn is None
    finally:
        await restored.close()


async def test_recovery_uses_matching_last_turn_before_orphan_cleanup(actor, monkeypatch):
    from zab.core import processes
    from zab.core.recovery import recover

    a, fake, backend = actor
    backend.kind = "claude"
    await send(a, fake, "first")
    a.turn["pgid"] = 12345
    reaper = AsyncMock()
    monkeypatch.setattr(processes, "reap_claude_turn", reaper)
    await recover(
        a,
        t.SessionInfo(
            native_id="native",
            cwd=a.row["workspace"],
            settings=t.SessionSettings(),
            resume_hint="resume",
            last_turn=t.TurnSummary(
                turn_id="turn1", status=t.TurnStatus.COMPLETED, final_text="finished answer"
            ),
        ),
    )
    reaper.assert_not_called()
    assert a.turn is None
    assert a.store.rows("turns", native_turn_id="turn1")[0]["state"] == "completed"
    assert sum(m["content"] == "finished answer" for m in fake.messages.values()) == 1
    assert not any("interrupted by bridge restart" in m["content"] for m in fake.messages.values())


@pytest.mark.parametrize("kind", ["codex", "claude"])
async def test_recovery_metadata_stays_codex_only(actor, kind):
    import json

    from zab.core.recovery import session_spec

    a, fake, backend = actor
    backend.kind = kind
    await send(a, fake, "first")
    a.row["settings_json"] = json.dumps(
        {
            "extra": {
                "owned_turn_ids": ["stale"],
                "client_ids": ["old"],
                "keep": "value",
            }
        }
    )
    a.store.set(f"client_ids:{a.row['id']}", ["new"])
    extra = session_spec(a).settings.extra
    if kind == "claude":
        stored = a.store.rows("sessions", id=a.row["id"])[0]
        assert json.loads(stored["settings_json"])["extra"] == {"keep": "value"}
    assert extra == (
        {"owned_turn_ids": ["turn1"], "client_ids": ["new"], "keep": "value"}
        if kind == "codex"
        else {"keep": "value"}
    )


async def test_restart_notice_retained_on_delivery_failure_then_deleted(actor):
    from zab.core.recovery import recover

    a, fake, backend = actor
    backend.kind = "claude"
    await send(a, fake, "first")
    key = f"restart_notice:{a.turn['id']}"
    status_id = a.turn["status_message_id"]
    edit = a.poster.edit

    async def fail_status(mid, *args, **kwargs):
        if mid == status_id:
            raise RuntimeError("offline")
        return await edit(mid, *args, **kwargs)

    a.poster.edit = AsyncMock(side_effect=fail_status)
    info = t.SessionInfo(
        native_id="native",
        cwd=a.row["workspace"],
        settings=t.SessionSettings(),
        resume_hint="resume",
    )
    await recover(a, info)
    notice = "⏹ interrupted by bridge restart; send a message to continue"
    assert a.store.get(key) == notice
    assert a.turn and not a.slot_owned
    a.poster.edit = edit
    await recover(a, info)
    assert fake.messages[status_id]["content"] == notice
    assert not a.store.rows("kv", key=key)
    assert a.turn is None


@pytest.mark.parametrize("zulip", [False, True])
async def test_actor_logs_safe_error_metadata_before_warning(actor, caplog, zulip):
    from zab.zulip.client import ZulipError

    a, fake, _ = actor
    error = ZulipError("BAD_REQUEST", 403) if zulip else ValueError("PRIVATE_REQUEST_CONTENT")
    error.args = ("PRIVATE_REQUEST_CONTENT",)
    a.manager.snapshot.side_effect = error
    post = a.post

    async def check_log_before_warning(content, *args, **kwargs):
        if content.startswith("⚠️"):
            assert "Session operation failed:" in caplog.text
        return await post(content, *args, **kwargs)

    a.post = check_log_before_warning
    await send(a, fake, "first")
    expected = "ZulipError code=BAD_REQUEST status=403" if zulip else "ValueError"
    assert "Session operation failed: " + expected in caplog.text
    assert "PRIVATE_REQUEST_CONTENT" not in caplog.text
    assert not any(r.exc_info for r in caplog.records)
    assert a.row["state"] == "error"
    assert any("⚠️" in m["content"] for m in fake.messages.values())


async def test_status_recovers_session_left_in_error_by_old_card_failure(actor):
    a, fake, backend = actor
    await send(a, fake, "first")
    original = a.row["card_message_id"]
    fake.refused_edits.add(original)
    a.state(state="error")
    backend.open_session.return_value = t.SessionInfo(
        native_id="native",
        cwd=a.row["workspace"],
        settings=t.SessionSettings(),
        resume_hint="resume",
        active_turn_id="turn1",
    )
    a.put(("!status",))
    await a.inbox.join()
    backend.open_session.assert_awaited_once()
    assert a.row["state"] == "running" and a.turn["native_turn_id"] == "turn1"
    assert a.row["card_message_id"] == original
    assert not any("⚠️" in m["content"] for m in fake.messages.values())


async def status_replies(a, fake):
    before = set(fake.messages)
    a.put(("!status",))
    await a.inbox.join()
    return [m["content"] for mid, m in fake.messages.items() if mid not in before]


async def test_status_replies_once_while_running(actor, monkeypatch):
    a, fake, _ = actor
    await send(a, fake, "first")
    await send(a, fake, "held one")
    await send(a, fake, "held two")
    a.actions = {
        str(i): t.ItemInfo(
            item_id=str(i), kind=t.ItemKind.COMMAND, status="completed", title="an action"
        )
        for i in range(7)
    }
    monkeypatch.setattr("zab.core.session.time.time", lambda: a.turn["started_at"] + 252)
    mid = a.turn["status_message_id"]
    assert await status_replies(a, fake) == [
        "⏳ Running · 4m 12s · 7 actions · 2 messages held · "
        f"[status message](https://zulip.example/#narrow/channel/1/near/{mid})"
        " · git: off (user git config)"
    ]
    assert a.row["state"] == "running"


@pytest.mark.parametrize("completed", [False, True])
async def test_status_replies_once_while_idle(actor, completed):

    a, fake, _ = actor
    expected = "💤 Idle · 0 turns"
    if completed:
        await send(a, fake, "first")
        await a.complete(
            t.TurnCompleted(
                session_id="native",
                turn_id="turn1",
                status=t.TurnStatus.COMPLETED,
                final_text="done",
            )
        )
        ended = a.store.rows("turns", session_id="s")[0]["ended_at"]
        from datetime import UTC, datetime

        expected = (
            "💤 Idle · 1 turn · last turn <time:"
            + datetime.fromtimestamp(ended, UTC).isoformat()
            + ">"
        )
    assert await status_replies(a, fake) == [expected + " · git: off (user git config)"]
    assert a.row["state"] == "idle"


async def test_status_replies_once_when_recovery_fails_without_private_details(actor):
    a, fake, backend = actor
    a.state(state="error")
    backend.open_session.side_effect = t.BackendUnavailable("PRIVATE_REQUEST @**all**\nsecret")
    assert await status_replies(a, fake) == [
        "⚠️ Error: BackendUnavailable; use !status to retry · recovery attempted"
        " · git: off (user git config)"
    ]
    assert a.row["state"] == "error"


async def test_status_reply_reports_recovered_state(actor):
    a, fake, backend = actor
    await send(a, fake, "first")
    a.state(state="error")
    backend.open_session.return_value = t.SessionInfo(
        native_id="native",
        cwd=a.row["workspace"],
        settings=t.SessionSettings(),
        resume_hint="resume",
        active_turn_id="turn1",
    )
    replies = await status_replies(a, fake)
    assert len(replies) == 1 and "\n" not in replies[0]
    assert replies[0].startswith("⏳ Running") and replies[0].endswith(
        " · recovery attempted · git: off (user git config)"
    )
    assert a.row["state"] == "running"


async def test_status_reply_reports_pending_answer_delivery(actor):
    a, fake, _ = actor
    await send(a, fake, "first")
    a.completion = t.TurnCompleted(
        session_id="native",
        turn_id="turn1",
        status=t.TurnStatus.COMPLETED,
        final_text="pending answer",
    )
    a.state(state="error")
    messages = await status_replies(a, fake)
    assert messages[0] == "pending answer"
    assert len(messages) == 2 and "\n" not in messages[1]
    assert messages[1].startswith("💤 Idle · 1 turn · last turn ")
    assert messages[1].endswith(" · pending answer delivery retried · git: off (user git config)")
    assert a.row["state"] == "idle" and a.completion is None


@pytest.mark.parametrize("peer", ["Codex · X", "Claude · X"])
async def test_coaddressed_input_explicitly_addresses_this_agent(actor, peer):
    a, _, backend = actor
    mid = await a.poster.client.send(1, "topic", "compare")
    a.store.set(f"addressed_peers:{a.row['bot']}:{mid}", [peer])
    a.put(Delivery(mid, 20, "Tester", "compare"))
    await a.inbox.join()
    await asyncio.sleep(0)
    await a.inbox.join()
    text = backend.start_turn.call_args.args[1].text
    assert text.startswith(f"[Addressed to you and to {peer}")
    assert "answer it yourself.]" in text and text.endswith("compare")


@pytest.mark.parametrize("kind,service", [("claude", "Claude"), ("codex", "ChatGPT")])
@pytest.mark.parametrize(
    "final_text",
    [None, " \n\t ", "\x00", "\x00\n", " \x00 \n"],
    ids=["no-text", "blank-text", "nul", "nul-nl", "nul-blanks"],
)
async def test_auth_failure_posts_only_subscription_guidance(actor, kind, service, final_text):
    """A turn that failed on sign-in with no text of the agent's (a blank one included, and one
    of NULs and blanks, which the renderer drops, #1385) gets the one line, never the error's
    text."""
    a, fake, backend = actor
    backend.kind = kind
    await send(a, fake, "first")
    before = set(fake.messages)
    event = t.TurnCompleted(
        session_id="native",
        turn_id="turn1",
        status=t.TurnStatus.FAILED,
        final_text=final_text,
        error=t.ErrorInfo(kind=t.ErrorKind.AUTH, message="PRIVATE_AUTH_ERROR"),
    )
    await a.complete(event)
    assert [m["content"] for mid, m in fake.messages.items() if mid not in before] == [
        f"⚠️ **Bridge** (not {kind.capitalize()}): This agent isn't connected to your {service} "
        "subscription yet: send me !login in a direct message."
    ]
    assert a.turn is None and not a.slot_owned
    a.backend.doctor.return_value = [t.Check(name="codex:login", ok=False)]
    assert "!login" in (await status_replies(a, fake))[0]


def auth_failed(final_text: str | None) -> t.TurnCompleted:
    """A turn that failed on sign-in after `final_text` (#1329); its error is never posted."""
    error = t.ErrorInfo(kind=t.ErrorKind.AUTH, message="PRIVATE_AUTH_ERROR decoy@example.org")
    return t.TurnCompleted(
        session_id="native",
        turn_id="turn1",
        status=t.TurnStatus.FAILED,
        final_text=final_text,
        error=error,
    )


def login_line(a, kind: str) -> str:
    """The line after an answer: the bridge's note, the owner's mention after its marker."""
    from zab.core.commands import login_required

    return a.note(f"@**Tester|20** {login_required(kind)}")


def new_posts(fake, before) -> list[str]:
    return [m["content"] for mid, m in fake.messages.items() if mid not in before]


@pytest.mark.parametrize("kind", ["claude", "codex"])
async def test_an_auth_failure_after_an_answer_posts_it_then_the_login_line(actor, kind):
    """#1329: a turn that answered, then failed on sign-in (a later loop of a Claude turn; the
    last agent message of a Codex one). The answer is posted as any answer is, then the diff,
    as files changed (#1442 item 9), then the login line in a message of its own, which
    carries the turn's one mention of the owner (SPEC §4.8: a failed turn mentions them
    once), in place of the "turn failed" ping. No error text; the answer links with the files
    the turn touched. The status message ends ❌ Failed, as on main."""
    import json

    a, fake, backend = actor
    backend.kind = kind
    await send(a, fake, "first")
    a.turn["start_snapshot"] = '{"ref":"before"}'
    a.manager.diff.return_value = t.DiffResult(
        files_changed=1, insertions=1, deletions=0, patch="+x", stat="1 file", changed=("a.py",)
    )
    seen = []
    render = a.renderer.render_agent_text

    async def spy(text, ctx):
        seen.append(ctx.turn_files)
        return await render(text, ctx)

    a.renderer.render_agent_text = spy
    before = set(fake.messages)
    await a.complete(auth_failed("First answer.\n\nSecond answer.\n"))
    answer, diff, line = posted = new_posts(fake, before)
    assert answer == "First answer.\n\nSecond answer.\n" and line == login_line(a, kind)
    assert diff.startswith("Changes: 1 file")
    assert sum("@**" in p for p in posted) == 1 and not any("turn failed" in p for p in posted)
    assert not any("decoy@" in p or "PRIVATE" in p for p in posted)
    assert seen == [frozenset({"a.py"})]
    (turn,) = a.store.rows("turns")
    assert turn["state"] == "failed" and len(json.loads(turn["final_message_ids"])) == 2
    assert fake.messages[turn["status_message_id"]]["content"].startswith("❌ **Failed**")
    assert a.store.get(f"login_line:{turn['id']}") is None  # forgotten once the turn settles


LONG_TITLE = "```spoiler " + "t" * 10_000 + "\nbody\n```"
ALL_FENCE = "~" * 20_000 + "\n" + ("word " * 15 + "\n\n") * 12_000  # about 1 MB


@pytest.mark.parametrize(
    "answer",
    [
        "\n\n".join(f"Part {i}. " + "word " * 400 for i in range(20)),
        "Found it.\n\n```spoiler Details\nThe first case",
        "Found it.\n\n```spoiler Details\n-----BEGIN PRIVATE KEY-----\nMIIEvQ",
        LONG_TITLE,
        "Answer.\n\n" + "~" * 5000,
        ALL_FENCE,
    ],
    ids=["uploaded", "open-spoiler", "open-spoiler-key", "long-title", "tilde-line", "all-fence"],
)
async def test_the_answer_before_the_login_line_is_rendered_as_any_answer(actor, answer):
    """Codex rounds 1 to 5 on #1366: the answer is rendered as on any completion, the same
    call with the same limit, and posted as its parts are, then the line alone. So an answer
    long enough to be uploaded (its preview and link), one that leaves a spoiler open, also on
    a private key, a spoiler whose opening line is longer than a part, and an all-fence preview
    look as on main, and the line is in none of them nor in the file. Every message fits; the
    all-fence answer, about 1 MB, renders in a fraction of a second, as on main (0.06 s of CPU
    here), not the seconds a split one character at a time took."""
    a, fake, backend = actor
    backend.kind = "claude"
    uploads = []

    async def upload(item):
        uploads.append(item)
        return "/user_uploads/1/ab/answer-turn1.md"

    a.context = replace(a.context, upload=upload, max_upload_bytes=2 << 20)
    rendered = []
    render = a.renderer.render_agent_text

    async def spy(text, ctx):
        parts = await render(text, ctx)
        rendered.append((text, ctx.max_message_length, list(parts)))
        return parts

    a.renderer.render_agent_text = spy
    await send(a, fake, "first")
    before = set(fake.messages)
    cpu = time.process_time()
    await a.complete(auth_failed(answer))
    cpu = time.process_time() - cpu
    ((text, limit, parts),) = rendered
    assert text == answer and limit == a.context.max_message_length
    assert new_posts(fake, before) == [*parts, login_line(a, "claude")]
    assert all(len(p) <= a.context.max_message_length - 200 for p in parts)
    for item in uploads:
        assert b"!login" not in await a.context.workspace.read_bytes(item.path, 2 << 20)
    assert cpu < 0.5


@pytest.mark.parametrize("fails", ["a-part", "the-line"])
async def test_a_retried_delivery_posts_the_login_line_once_after_the_answer(actor, fails):
    """#1329: Zulip refuses a post (the fake's 502): the answer's second part, or the line.
    The turn waits as `delivery_pending`, with no line before the answer is all delivered.
    The retry (`!status`'s) posts what is left of the answer, then the line, once."""
    a, fake, backend = actor
    backend.kind = "claude"
    await send(a, fake, "first")
    a.renderer.render_agent_text = AsyncMock(return_value=["part one", "part two"])
    original = a.post
    target = "part two" if fails == "a-part" else login_line(a, "claude")
    refused: list[str] = []

    async def refuse_once(content, *args):
        if content == target and not refused:
            refused.append(content)
            fake.post_failure = 502
        try:
            return await original(content, *args)
        finally:
            fake.post_failure = None

    a.post = refuse_once
    before = set(fake.messages)
    await a.complete(auth_failed("an answer"))
    (turn,) = a.store.rows("turns")
    assert turn["state"] == "delivery_pending" and refused == [target]
    pending = a.note("Answer delivery is pending; use !status to retry.")
    first = ["part one", pending] if fails == "a-part" else ["part one", "part two", pending]
    assert new_posts(fake, before) == first
    await a.complete(a.completion)
    rest = ["part two"] if fails == "a-part" else []
    assert new_posts(fake, before) == [*first, *rest, login_line(a, "claude")]
    assert a.store.rows("turns")[0]["state"] == "failed" and a.turn is None


async def test_a_retry_whose_render_comes_out_shorter_still_posts_the_line(actor):
    """#1329: a retry renders the answer again, and the cursor posts what is past the parts
    already posted; a render that comes out shorter leaves no part to post (a follow-up for
    every answer), but the line, kept apart from that cursor, is still posted, once."""
    a, fake, backend = actor
    backend.kind = "claude"
    await send(a, fake, "first")
    a.renderer.render_agent_text = AsyncMock(return_value=["part one", "part two"])
    original = a.post

    async def refuse_the_line(content, *args):
        if content == login_line(a, "claude"):
            raise ZulipError("SERVER_ERROR", 502)
        return await original(content, *args)

    a.post = refuse_the_line
    before = set(fake.messages)
    await a.complete(auth_failed("an answer"))
    a.post = original
    a.renderer.render_agent_text = AsyncMock(return_value=["part one, shorter"])
    await a.complete(a.completion)
    posted = new_posts(fake, before)
    assert posted[:2] == ["part one", "part two"] and posted[-1] == login_line(a, "claude")
    assert posted.count(login_line(a, "claude")) == 1 and a.turn is None


@pytest.mark.parametrize("kind", ["codex", "claude"])
async def test_an_auth_failure_with_only_a_backend_note(actor, kind):
    """Codex round 1 on #1366: Codex's note that a sub-agent still ran, with no agent message
    before the failure, is no answer: the login line alone, exactly as on main. Claude's note
    that a message sent during the turn never reached it is the participant's to act on: it
    is posted as an answer would be, then the line, so that the message is sent again after
    `!login`."""
    from zab.backends.claude import _with_undelivered_note
    from zab.backends.codex_events import subagent_note
    from zab.core.commands import login_required

    a, fake, backend = actor
    backend.kind = kind
    await send(a, fake, "first")
    before = set(fake.messages)
    event = auth_failed(None)
    if kind == "codex":
        expected = [a.note(login_required(kind))]
        event = replace(event, final_text=subagent_note(1))
    else:
        event = _with_undelivered_note(event, 1)
        expected = [event.final_text, login_line(a, kind)]
    await a.complete(event)
    assert new_posts(fake, before) == expected


async def test_a_second_publish_posts_neither_the_answer_nor_the_line_again(actor):
    """Review round 1 on #1366, N1: the `login_line:` check, which a failure past the line
    (`report_fork`, a crash before the turn settles) leaves to stop a second line."""
    a, fake, backend = actor
    backend.kind = "claude"
    await send(a, fake, "first")
    before = set(fake.messages)
    event = auth_failed("My answer.")
    a.completion = event
    await a.publish_completion(event)
    await a.publish_completion(event)  # the retry after a failure past the line
    assert new_posts(fake, before) == ["My answer.", login_line(a, "claude")]


async def test_an_answer_that_fails_to_render_still_gets_the_login_line(actor):
    """#1329: the renderer's fallback for an answer it can't format, as on main, then the
    line."""
    a, fake, backend = actor
    backend.kind = "claude"
    await send(a, fake, "first")
    a.renderer.render_agent_text = AsyncMock(side_effect=RuntimeError("boom"))
    before = set(fake.messages)
    await a.complete(auth_failed("An answer"))
    fallback = a.note("Unable to format this answer. View it in the terminal.")
    assert new_posts(fake, before) == [fallback, login_line(a, "claude")]


def store_files(a) -> bytes:
    """The store's database and its write-ahead log, as a reader of the disk has them."""
    return b"".join(
        (a.store.state_dir / name).read_bytes()
        for name in ("zab.db", "zab.db-wal")
        if (a.store.state_dir / name).exists()
    )


def refuse_first(a, target: str) -> None:
    """Zulip refuses the first post that starts with `target`: the turn's delivery waits."""
    original = a.post

    async def post(content, *args):
        if content.startswith(target):
            a.post = original
            raise ZulipError("SERVER_ERROR", 502)
        return await original(content, *args)

    a.post = post


async def test_a_sign_in_failure_waits_with_its_kind_alone(actor):
    """#1382 (SPEC §1.2, §6.3): while an AUTH turn's delivery waits, `completion:{turn}` keeps
    its kind and the agent's text, nothing of the error's message, which can hold an account's
    e-mail or a login URL's code; the actor's own copy neither. A restart's retry needs no more:
    it posts the answer, then the line. Nothing of the error is in the store's files after."""
    a, fake, backend = actor
    backend.kind = "claude"
    await send(a, fake, "first")
    turn_id = a.turn["id"]
    refuse_first(a, "My answer.")
    before = set(fake.messages)
    await a.complete(auth_failed("My answer."))
    assert a.store.rows("turns")[0]["state"] == "delivery_pending"
    stored = a.store.get(f"completion:{turn_id}")
    auth = {"kind": "auth", "message": "", "retry_after_s": None, "raw": None}
    assert stored["error"] == auth and stored["final_text"] == "My answer."
    assert a.completion.error == t.ErrorInfo(kind=t.ErrorKind.AUTH, message="")
    await a.close()
    restored = SessionActor(
        a.row.copy(), a.store, backend, a.poster, a.renderer, a.manager, a.context, a.slots,
        machine="test", resume="resume",
    )  # fmt: skip
    try:
        await restored.complete(restored.completion)
    finally:
        await restored.close()
    pending = a.note("Answer delivery is pending; use !status to retry.")
    assert new_posts(fake, before) == [pending, "My answer.", login_line(restored, "claude")]
    assert a.store.get(f"completion:{turn_id}") is None
    assert b"PRIVATE_AUTH_ERROR" not in store_files(a) and b"decoy@" not in store_files(a)


async def test_an_earlier_releases_pending_sign_in_failure_is_kept_as_its_kind(actor):
    """Codex round 2 on #1382: an AUTH turn that a release before #1382 left pending, its row
    holding the error's text. The actor made at the next start holds the kind alone, and so
    does the row, at once, not at the first retry; the retry then posts the answer and line."""
    a, fake, backend = actor
    backend.kind = "claude"
    await send(a, fake, "first")
    turn_id = a.turn["id"]
    refuse_first(a, "My answer.")
    before = set(fake.messages)
    await a.complete(auth_failed("My answer."))
    key = f"completion:{turn_id}"
    earlier = a.store.get(key)
    earlier["error"]["message"] = "Token revoked for zab-decoy@example.org; ?code=DECOY1382CODE"
    a.store.set(key, earlier)
    await a.close()
    restored = SessionActor(
        a.row.copy(), a.store, backend, a.poster, a.renderer, a.manager, a.context, a.slots,
        machine="test", resume="resume",
    )  # fmt: skip
    try:
        assert restored.completion.error == t.ErrorInfo(kind=t.ErrorKind.AUTH, message="")
        assert a.store.get(key)["error"]["message"] == ""
        assert a.store.get(key)["final_text"] == "My answer."
        await restored.complete(restored.completion)
    finally:
        await restored.close()
    pending = a.note("Answer delivery is pending; use !status to retry.")
    assert new_posts(fake, before) == [pending, "My answer.", login_line(restored, "claude")]


TOKEN = "sk-proj-" + "D1382" * 8
#: A zuliprc line's key that the cut leaves alone on its line (Codex round 1 on #1382): before
#: the cut, " (expired)" after it keeps the whole-line rule from matching
CUT_KEY = "x" * 963 + "\nkey=" + "A" * 32 + " (expired)"


@pytest.mark.parametrize(
    ("message", "secret", "kept"),
    [
        (f"boom\x00 {TOKEN}\n" + "x" * 2000, TOKEN, ("boom [redacted openai key]\n" + "x" * 2000)),
        (CUT_KEY, "A" * 32, "x" * 963 + "\n[redacted zulip api key]"),
    ],
    ids=["token", "key-left-by-the-cut"],
)
async def test_a_failed_turns_error_is_kept_as_it_is_posted(actor, message, secret, kept):
    """#1382: any other error waits in the store as the failed turn posts it, NULs dropped,
    redacted, cut and redacted again (§11.6), never more: a Codex error's message comes from
    the daemon unredacted (`codex_events.error_info`)."""
    a, fake, backend = actor
    backend.kind = "codex"
    await send(a, fake, "first")
    turn_id = a.turn["id"]
    refuse_first(a, "An answer.")
    await a.complete(
        t.TurnCompleted(
            session_id="native", turn_id="turn1", status=t.TurnStatus.FAILED,
            final_text="An answer.", error=t.ErrorInfo(kind=t.ErrorKind.OTHER, message=message),
        )
    )  # fmt: skip
    assert a.store.get(f"completion:{turn_id}")["error"]["message"] == kept[:1000]
    before = set(fake.messages)
    await a.complete(a.completion)
    assert new_posts(fake, before)[0] == "An answer.\n\n" + a.note(f"other: {kept[:1000]}")
    assert secret.encode() not in store_files(a)


async def test_a_completion_keeps_no_codex_diff_and_its_settle_deletes_the_row(actor):
    """#1439: Codex's `native_diff`, which nothing reads and which can hold a change to a file
    the topic's diff hides (§11.4), is kept neither by the actor nor in `completion:{turn}`; and
    the turn's settle deletes that row, which releases before set to `null` for good, and the
    mark that its "Answer delivery is pending" note went out (`completion_warning:`), which they
    never deleted (#1439 item 9)."""
    a, fake, backend = actor
    backend.kind = "codex"
    await send(a, fake, "first")
    turn_id = a.turn["id"]
    refuse_first(a, "An answer.")
    diff = "--- a/.env\n+++ b/.env\n+OPENAI_API_KEY=D1439NATIVEDIFF\n"
    await a.complete(
        t.TurnCompleted(
            session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED,
            final_text="An answer.", native_diff=diff,
        )
    )  # fmt: skip
    assert a.store.rows("turns")[0]["state"] == "delivery_pending"
    assert a.store.get(f"completion:{turn_id}")["native_diff"] is None
    assert a.completion.native_diff is None
    assert a.store.get(f"completion_warning:{turn_id}") is True
    await a.complete(a.completion)  # the retry delivers it
    rows = a.store.db.execute("SELECT key FROM kv WHERE key GLOB 'completion*'").fetchall()
    assert a.store.rows("turns")[0]["state"] == "completed" and rows == []
    assert b"D1439NATIVEDIFF" not in store_files(a)


async def test_an_earlier_releases_pending_codex_diff_is_dropped_at_restore(actor):
    """Codex round 1 on #1439: a row an earlier release left pending, holding Codex's
    `native_diff`. The actor made at the next start holds none, and the row is rewritten at
    once, not at the first retry, which Zulip or the backend may hold off."""
    a, fake, backend = actor
    backend.kind = "codex"
    await send(a, fake, "first")
    turn_id = a.turn["id"]
    refuse_first(a, "An answer.")
    await a.complete(
        t.TurnCompleted(
            session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED,
            final_text="An answer.",
        )
    )  # fmt: skip
    key = f"completion:{turn_id}"
    earlier = a.store.get(key)
    earlier["native_diff"] = "--- a/.env\n+++ b/.env\n+OPENAI_API_KEY=D1439EARLIERDIFF\n"
    a.store.set(key, earlier)
    await a.close()
    restored = SessionActor(
        a.row.copy(), a.store, backend, a.poster, a.renderer, a.manager, a.context, a.slots,
        machine="test", resume="resume",
    )  # fmt: skip
    try:
        assert restored.completion.native_diff is None
        assert a.store.get(key) == earlier | {"native_diff": None}
    finally:
        await restored.close()


async def test_an_error_whose_message_is_no_string_still_settles(actor):
    """Codex round 1 on #1382: a daemon's error with a `null` message (`codex_events.error_info`
    passes it on) is kept as `(no message)`; the completion goes out and the turn's slot is
    released, as before `kept_error`, which runs ahead of `complete()`'s cleanup."""
    a, fake, backend = actor
    backend.kind = "codex"
    await send(a, fake, "first")
    before = set(fake.messages)
    error = t.ErrorInfo(kind=t.ErrorKind.OTHER, message=None)  # type: ignore[arg-type]
    await a.complete(
        t.TurnCompleted(
            session_id="native", turn_id="turn1", status=t.TurnStatus.FAILED,
            final_text="An answer.", error=error,
        )
    )  # fmt: skip
    assert new_posts(fake, before)[0] == "An answer.\n\n" + a.note("other: (no message)")
    assert a.turn is None and not a.slot_owned and not a.slots.locked()


async def test_a_lost_claude_refresh_race_is_reported_as_transient_not_login(actor):
    """The Claude backend's error after its retries (claude_stream.REFRESH_RACE_MESSAGE): one
    plain sentence, without "(no final message)" or the raw kind word (#307 item 2)."""
    from zab.backends.claude_stream import REFRESH_RACE_MESSAGE

    a, fake, backend = actor
    backend.kind = "claude"
    await send(a, fake, "first")
    before = set(fake.messages)
    error = t.ErrorInfo(
        kind=t.ErrorKind.BACKEND_UNAVAILABLE, message=REFRESH_RACE_MESSAGE, retry_after_s=60.0
    )
    await a.complete(
        t.TurnCompleted(
            session_id="native", turn_id="turn1", status=t.TurnStatus.FAILED, error=error
        )
    )
    posted = [m["content"] for mid, m in fake.messages.items() if mid not in before]
    assert posted[0] == a.note(REFRESH_RACE_MESSAGE)  # the answer; then the failure ping
    assert all("backend_unavailable" not in p and "(no final message)" not in p for p in posted)
    sentence = REFRESH_RACE_MESSAGE
    assert sentence.startswith("Claude could not refresh its sign-in")
    assert sentence.endswith("send your message again in a minute.")
    assert sentence.count(".") == 1 and "\n" not in sentence  # one sentence
    assert "!login" not in sentence and "backend_unavailable" not in sentence


async def test_a_transient_error_after_some_text_keeps_the_text(actor):
    """Text from before the failure stays; the plain sentence follows, still without the kind."""
    a, fake, backend = actor
    backend.kind = "claude"
    await send(a, fake, "first")
    before = set(fake.messages)
    error = t.ErrorInfo(kind=t.ErrorKind.BACKEND_UNAVAILABLE, message="Try again in a minute.")
    await a.complete(
        t.TurnCompleted(
            session_id="native",
            turn_id="turn1",
            status=t.TurnStatus.FAILED,
            final_text="Half an answer",
            error=error,
        )
    )
    posted = "\n".join(m["content"] for mid, m in fake.messages.items() if mid not in before)
    assert "Half an answer\n\n" + a.note("Try again in a minute.") in posted
    assert "backend_unavailable" not in posted and "(no final message)" not in posted


async def test_other_failures_still_name_their_kind(actor):
    """A failed turn's error of a kind without advice keeps its kind, marked as the bridge's words
    (#677); `test_failed_turn_advice.py` has every kind."""
    a, fake, backend = actor
    backend.kind = "codex"
    await send(a, fake, "first")
    before = set(fake.messages)
    error = t.ErrorInfo(kind=t.ErrorKind.SANDBOX, message="no user namespace")
    await a.complete(
        t.TurnCompleted(
            session_id="native", turn_id="turn1", status=t.TurnStatus.FAILED, error=error
        )
    )
    posted = "\n".join(m["content"] for mid, m in fake.messages.items() if mid not in before)
    assert "(no final message)\n\n⚠️ **Bridge** (not Codex): sandbox: no user namespace" in posted


@pytest.mark.parametrize(
    "peer_start,peer_end,same_folder,expected",
    [
        (101, None, True, True),  # peer still running
        (95, 105, True, True),  # peer already finished
        (90, 100, True, False),  # adjacent, no overlap
        (120, 130, True, False),  # starts after this diff
        (101, None, False, False),  # another worktree
    ],
)
async def test_diff_warns_only_for_overlapping_workspace_turns(
    actor, monkeypatch, peer_start, peer_end, same_folder, expected
):
    a, fake, _ = actor
    await send(a, fake, "go")
    a.turn["started_at"] = 100
    a.turn["start_snapshot"] = '{"ref":"before"}'
    peer = a.row | {
        "id": "peer",
        "bot": "claude",
        "native_id": "peer-native",
        "card_message_id": 999,
        "topic": "another topic",
    }
    if not same_folder:
        peer["workspace"] += "/another-worktree"
        peer["repo_root"] += "/another-worktree"
    a.store.insert("sessions", **peer)
    a.store.insert(
        "turns",
        session_id="peer",
        native_turn_id="peer-turn",
        trigger_msg_ids="[]",
        state="running" if peer_end is None else "completed",
        started_at=peer_start,
        ended_at=peer_end,
    )
    a.store.set("bot_name:claude", "Claude · Owner")
    a.manager.diff.return_value = t.DiffResult(
        files_changed=1,
        insertions=1,
        deletions=0,
        stat="x.py | 1 +",
        changed=("x.py",),
        new_untracked=(),
        patch="diff --git a/x.py b/x.py\n+change",
    )
    monkeypatch.setattr("zab.core.session.time.time", lambda: 110)
    await a.complete(
        t.TurnCompleted(
            session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED, final_text="answer"
        ),
        drain=False,
    )
    notes = [
        m["content"] for m in fake.messages.values() if "active in the same folder" in m["content"]
    ]
    assert bool(notes) is expected
    if expected:
        assert len(notes) == 1 and "Claude · Owner" in notes[0]
        assert "Changes" in notes[0]


STEER = t.Capabilities(steer=True, live_attach=True, rename=True)


def taken_in(client_id, turn="turn1"):
    """What a backend reports when the agent takes an input in (#654)."""
    item = t.ItemInfo(
        item_id=f"user-{client_id}",
        kind=t.ItemKind.USER_MESSAGE,
        status=t.ItemStatus.COMPLETED,
        title="also this",
        text="also this",
        client_id=client_id,
    )
    return t.ItemCompleted(session_id="native", turn_id=turn, item=item)


def reactions(fake, mid):
    return [r["emoji_name"] for r in fake.messages[mid]["reactions"]]


async def test_a_steer_is_marked_read_when_the_agent_takes_it_in(actor):
    """#654: ↪️ when the message is written into the turn, ✅ beside it when the backend
    reports that the agent took it in. The prompt's report, another turn's, an unknown id and
    a repeat mark nothing more."""
    a, fake, backend = actor
    first = await send(a, fake, "first")
    prompt = backend.start_turn.call_args.args[1]
    backend.capabilities = STEER
    mid = await send(a, fake, "also this")
    steer = backend.steer.call_args.args[2]
    assert reactions(fake, mid) == ["arrow_right_hook"]
    for event in (taken_in(prompt.client_id), taken_in("other"), taken_in(steer.client_id, "t9")):
        a.put(event)
    await a.inbox.join()
    assert reactions(fake, mid) == ["arrow_right_hook"] and reactions(fake, first) == ["eyes"]
    a.put(taken_in(steer.client_id))
    a.put(taken_in(steer.client_id))
    await a.inbox.join()
    assert reactions(fake, mid) == ["arrow_right_hook", "check"]
    assert a.row["state"] == "running" and not a.steered


async def test_a_failed_read_mark_is_only_logged(actor, caplog):
    a, fake, backend = actor
    await send(a, fake, "first")
    backend.capabilities = STEER
    await send(a, fake, "also this")
    steer = backend.steer.call_args.args[2]
    a.react = AsyncMock(side_effect=ZulipError("BAD_REQUEST", 400))
    a.put(taken_in(steer.client_id))
    await a.inbox.join()
    assert a.react.await_args.args[1] == "check"
    assert a.row["state"] == "running"
    assert not any(m["content"].startswith("⚠️") for m in fake.messages.values())
    assert "Read mark failed" in caplog.text


async def test_the_status_shows_the_last_notes_and_no_running_time(actor):
    """#654: the last three notes, newest last, kept while the agent starts its next message;
    all of it afresh for the next turn. #754: a running step shows no time of its own, which
    would change the message only because time passed."""
    a, fake, _ = actor
    await send(a, fake, "first")

    def message(n, text, cls=t.ItemCompleted):
        item = t.ItemInfo(
            item_id=f"m{n}", kind=t.ItemKind.AGENT_MESSAGE, status=t.ItemStatus.COMPLETED,
            title=text, text=text,
        )  # fmt: skip
        return cls(session_id="native", turn_id="turn1", item=item)

    def command(status, cls):
        item = t.ItemInfo(item_id="c", kind=t.ItemKind.COMMAND, status=status, title="sleep 300")
        return cls(session_id="native", turn_id="turn1", item=item)

    for n, text in enumerate(["one", "two", "three", "four"]):
        a.put(message(n, text))
    a.put(message(9, "", t.ItemStarted))  # Codex starts each message empty
    a.put(command(t.ItemStatus.IN_PROGRESS, t.ItemStarted))
    await a.inbox.join()
    before = a.status_text()
    a.turn["started_at"] -= 200  # as if it started 200 s ago: nothing in the message changes
    a.put(command(t.ItemStatus.IN_PROGRESS, t.ItemStarted))
    await a.inbox.join()
    assert before.splitlines()[1:] == a.status_text().splitlines()[1:]
    assert a.status_text().splitlines()[1:] == [
        "- ⏳ ` sleep 300 `",
        "> two",
        ">",
        "> three",
        ">",
        "> four",
    ]
    a.put(command(t.ItemStatus.COMPLETED, t.ItemCompleted))
    await a.inbox.join()
    assert a.status_text().splitlines()[1] == "- ✅ ` sleep 300 `"
    a.put(t.TurnCompleted(session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED))
    await a.inbox.join()
    await send(a, fake, "second")
    assert a.turn["native_turn_id"] == "turn2"
    assert not (a.notes or a.actions or a.steered)


DECOY = "Q7xK" + "a1B2" * 7  # 32 alphanumerics: a fake zuliprc key


async def test_a_failed_turns_error_is_redacted_before_it_is_cut(actor):
    a, fake, _backend = actor
    await send(a, fake, "first")
    before = set(fake.messages)
    error = t.ErrorInfo(kind=t.ErrorKind.OTHER, message="x" * 990 + "\nkey=" + DECOY + "\nend")
    await a.complete(
        t.TurnCompleted(
            session_id="native", turn_id="turn1", status=t.TurnStatus.FAILED, error=error
        )
    )
    posted = "\n".join(m["content"] for mid, m in fake.messages.items() if mid not in before)
    assert "other: xxx" in posted and DECOY[:4] not in posted


async def on_a_still_clock(a):
    """The actor's Zulip clock, still from now on (`FrozenClock`), its refresh timer on it, and
    the times and contents of the PATCHes sent, by message."""
    a.poster.client.budget.clock = clock = FrozenClock(time.time())
    a.timer.cancel()
    a.timer = asyncio.create_task(a._ticks())
    sent: dict[int, list[tuple[float, str]]] = {}
    request = a.poster.client.request

    async def timed(method, endpoint, **params):
        if method == "PATCH":
            sent.setdefault(int(endpoint.split("/")[1]), []).append((clock.now, params["content"]))
        return await request(method, endpoint, **params)

    a.poster.client.request = timed
    return clock, sent


async def later(a, clock, seconds):
    """`seconds` pass; the refresh timer and the held edits act on it, then the actor."""
    clock.advance(seconds)
    for _ in range(10):
        await asyncio.sleep(0)
    await a.inbox.join()


async def test_a_three_hour_busy_turn_edits_its_status_within_the_bounds(actor):
    """#754: a turn that runs three hours, with a new action every 20 s, a note every minute,
    a plan update every five, an approval, the periodic refresh (a minute in, then every
    `edit_interval`) and the model's own edit, edits its status message at most `MAX_EDITS`
    times, never less than `GAP` apart but for its summary; the last refresh says that updates
    are paused, and the summary still comes. The approval request gets its one edit."""
    a, fake, _backend = actor
    clock, sent = await on_a_still_clock(a)
    await send(a, fake, "work for three hours")
    mid = a.turn["status_message_id"]
    clock.advance(a.turn["started_at"] - clock.now)  # the turn's start, on the still clock
    assert a.edit_interval == 300
    a.put(t.TurnStarted(session_id="native", turn_id="turn1", model="m", effort="high"))
    for second in range(0, 3 * 3600, 20):
        n = second // 20
        item = t.ItemInfo(
            item_id=f"c{n}", kind=t.ItemKind.COMMAND, status=t.ItemStatus.COMPLETED, title=f"s{n}"
        )
        a.put(t.ItemCompleted(session_id="native", turn_id="turn1", item=item))
        if second % 60 == 0:
            note = replace(item, item_id=f"m{n}", kind=t.ItemKind.AGENT_MESSAGE, text=f"note {n}")
            a.put(t.ItemCompleted(session_id="native", turn_id="turn1", item=note))
        if second % 300 == 0:
            plan = ((f"part {n}", "in_progress"), ("the rest", "pending"))
            a.put(t.PlanUpdated(session_id="native", turn_id="turn1", steps=plan))
        await a.inbox.join()
        assert set(a.poster.held) <= {mid}  # one held edit at most, never a queue
        await later(a, clock, 20)
    a.turn["started_at"] -= 3 * 3600  # the wall clock's three hours
    a.put(t.TurnCompleted(session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED))
    await a.inbox.join()
    times = [when for when, _ in sent[mid]]
    contents = [content for _, content in sent[mid]]
    assert len(times) == MAX_EDITS
    start = times[0]  # the model's edit, as the turn starts
    assert [round(x - start) for x in times[1:4]] == [60, 360, 660]  # a minute in, then 300 s
    assert all(b - a >= GAP for a, b in pairwise(times[:-1]))
    assert contents[-2].endswith(PAUSED) and not any(PAUSED in c for c in contents[:-2])
    assert contents[-1] == fake.messages[mid]["content"]
    assert contents[-1].startswith("✅ **Done** · 180m 00s · ")
    assert times[-1] == clock.now  # the summary at once, whatever the gap
    assert set(sent) == {mid}


async def test_a_held_status_edit_that_failed_is_tried_again(actor):
    """Codex round 1 on #755: a refresh within the edit gap is held and sent later, with nothing
    waiting for it. If that send fails, the next refresh must not take the content as shown."""
    a, fake, _backend = actor
    a.poster.client.budget.clock = clock = FrozenClock()  # the refresh timer not on it
    await send(a, fake, "start")
    mid = a.turn["status_message_id"]
    a.put(t.TurnStarted(session_id="native", turn_id="turn1", model="m"))
    await a.inbox.join()  # the model's edit, at once
    item = t.ItemInfo(item_id="c", kind=t.ItemKind.COMMAND, status=t.ItemStatus.IN_PROGRESS,
                      title="make all")  # fmt: skip
    a.put(t.ItemStarted(session_id="native", turn_id="turn1", item=item))
    a.put("tick")
    await a.inbox.join()
    assert mid in a.poster.held and "make all" not in fake.messages[mid]["content"]
    fake.offline = True
    clock.advance(GAP)
    await until(lambda: not a.poster.held and not a.poster.edits)  # sent, and failed
    fake.offline = False
    assert "make all" not in fake.messages[mid]["content"] and a.last_status == ""
    a.put("tick")
    await a.inbox.join()
    clock.advance(GAP)  # the failed send counted: a gap after it
    await until(lambda: "make all" in fake.messages[mid]["content"])


async def test_a_short_turn_shows_what_it_does_a_minute_in(actor):
    """#754: a 90 s turn's status message gets its periodic refresh one edit gap (60 s) after
    the turn started, showing its running step, and then only its summary."""
    a, fake, _backend = actor
    clock, sent = await on_a_still_clock(a)
    await send(a, fake, "a short one")
    mid, start = a.turn["status_message_id"], a.turn["started_at"]
    clock.advance(start - clock.now)  # the turn's start, on the still clock
    item = t.ItemInfo(item_id="c", kind=t.ItemKind.COMMAND, status=t.ItemStatus.IN_PROGRESS,
                      title="sleep 80")  # fmt: skip
    await later(a, clock, 10)
    a.put(t.ItemStarted(session_id="native", turn_id="turn1", item=item))
    await a.inbox.join()
    for _ in range(4):
        await later(a, clock, 10)
    assert mid not in sent  # 50 s in
    await later(a, clock, 10)
    assert [(when - start, "sleep 80" in body) for when, body in sent[mid]] == [(60, True)]
    await later(a, clock, 30)
    a.put(t.TurnCompleted(session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED))
    await a.inbox.join()
    assert [when - start for when, _ in sent[mid]] == [60, 90]
    assert sent[mid][-1][1].startswith("✅ **Done** · ")


async def test_the_summary_shows_the_turns_tokens_in_its_one_edit(actor):
    """#1099: the turn's usage is in the summary itself, its one final edit; its restore
    after a restart is the next test."""
    a, fake, _backend = actor
    _clock, sent = await on_a_still_clock(a)
    await send(a, fake, "count my tokens")
    mid = a.turn["status_message_id"]
    usage = t.TokenUsage(
        input_tokens=60 + 15312 + 179471,
        output_tokens=1388,
        cache_write_tokens=15312,
        cache_read_tokens=179471,
        cost_usd=0.05,
    )
    turn_id = a.turn["id"]
    a.put(
        t.TurnCompleted(
            session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED, usage=usage
        )
    )
    await a.inbox.join()
    (summary,) = [content for _, content in sent[mid]]
    line = "Tokens: in 60 · cache write 15.3k · cache read 179.5k · out 1.4k"
    assert summary.startswith("✅ **Done** · ") and summary.splitlines()[1] == line
    assert "0.05" not in summary
    assert a.store.get(f"completion:{turn_id}") is None  # delivered: nothing kept


@dataclass(frozen=True, slots=True, kw_only=True)
class TokenUsageV0222:
    """`TokenUsage` as v0.2.22 has it, before #1099's two fields."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    context_window: int | None = None
    cost_usd: float | None = None


def restore_v0222(payload: dict) -> t.TurnCompleted:
    """v0.2.22's restore of `completion:{turn}` (`SessionActor.__init__`), with its own
    `TokenUsage`: no filter, so an unknown field raises TypeError and the bot can't start."""
    payload["status"] = t.TurnStatus(payload["status"])
    if payload.get("error"):
        payload["error"]["kind"] = t.ErrorKind(payload["error"]["kind"])
        payload["error"] = t.ErrorInfo(**payload["error"])
    if payload.get("usage"):
        payload["usage"] = TokenUsageV0222(**payload["usage"])
    return t.TurnCompleted(**payload)


async def test_a_waiting_completions_tokens_survive_a_restart_and_a_rollback(actor):
    """#1099, review of #1101: a completion whose answer waits keeps its cache counts apart
    (`completion_usage:`), so that v0.2.22's restore still reads `completion:` after a
    rollback; a restart merges them back, and a later zab's field is dropped. A delivered
    answer clears both keys."""
    from zab.zulip.client import ZulipError

    a, fake, backend = actor
    await send(a, fake, "first")
    turn_id = a.turn["id"]
    original = a.post

    async def fail_answer(content, *args):
        if content == "x":
            raise ZulipError("SERVER_ERROR", 500)
        return await original(content, *args)

    a.post = fail_answer
    usage = t.TokenUsage(
        input_tokens=9, output_tokens=2, total_tokens=11, cache_read_tokens=4, cache_write_tokens=3
    )
    await a.complete(
        t.TurnCompleted(
            session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED,
            final_text="x", usage=usage,
        )
    )  # fmt: skip
    assert a.store.rows("turns", native_turn_id="turn1")[0]["state"] == "delivery_pending"
    stored = a.store.get(f"completion:{turn_id}")
    assert restore_v0222(stored).usage == TokenUsageV0222(
        input_tokens=9, output_tokens=2, total_tokens=11
    )
    later = a.store.get(f"completion_usage:{turn_id}") | {"from_a_later_zab": 1}
    a.store.set(f"completion_usage:{turn_id}", later)
    await a.close()
    restored = SessionActor(
        a.row.copy(), a.store, backend, a.poster, a.renderer, a.manager, a.context, a.slots,
        machine="test", resume="resume",
    )  # fmt: skip
    assert restored.completion.usage == usage
    line = "Tokens: in 2 · cache write 3 · cache read 4 · out 2"
    assert restored.status_text().splitlines()[1] == line
    await restored.complete(restored.completion)  # delivered now
    assert a.store.get(f"completion:{turn_id}") is None
    assert a.store.get(f"completion_usage:{turn_id}") is None


async def test_a_refresh_with_nothing_new_edits_nothing(actor):
    """#754: a turn with nothing new a minute in gets no edit at its refresh's look: `begin`
    records what it posted as shown. Its clock starts at the turn's own start (review of
    #755: a clock moved back made an earlier form of this test pass without that record)."""
    a, fake, _backend = actor
    clock, sent = await on_a_still_clock(a)
    await send(a, fake, "nothing to show yet")
    mid, start = a.turn["status_message_id"], a.turn["started_at"]
    assert start >= clock.now
    clock.advance(start - clock.now)  # forward, to the turn's start
    looked = []
    tick = a.tick

    async def counted():
        looked.append(clock.now - start)
        await tick()

    a.tick = counted
    for _ in range(7):
        await later(a, clock, 10)
    assert looked == [60]  # the refresh's first look, a minute in
    assert mid not in sent  # edited nothing


async def test_a_summary_whose_last_edit_was_spent_is_posted_anew(actor):
    """Codex round 2 on #755: after 19 refreshes, the summary's edit is the message's last. If
    it fails in a way that may have landed, it counts, so its retry can't edit the message: the
    summary is posted as a new status message instead, never taken as shown."""
    a, fake, _backend = actor
    await send(a, fake, "start")
    mid = a.turn["status_message_id"]
    bounds = a.poster.client.edit_bounds
    bounds.messages[mid] = (MAX_EDITS - 1, 0.0)  # 19 edits made: only the final one is left
    fake.offline = True
    a.put(t.TurnCompleted(session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED))
    await a.inbox.join()
    assert a.completion and bounds.edits(mid) == MAX_EDITS  # the failed final edit counted
    fake.offline = False
    await a.complete(a.completion)  # the retry, as `!status` or the reconnect makes it
    assert not a.completion and not fake.messages[mid]["content"].startswith("✅")
    (turn,) = a.store.rows("turns", native_turn_id="turn1")
    assert turn["status_message_id"] != mid
    assert fake.messages[turn["status_message_id"]]["content"].startswith("✅ **Done** · ")


async def test_only_the_summary_skips_the_gap_while_an_answer_waits(actor):
    """Review of #755: while a turn's answer waits for delivery, a `stopping` or `backend
    reconnecting` status is no final edit: it waits for its gap like any other. The summary
    itself still goes at once."""
    a, fake, _backend = actor
    a.poster.client.budget.clock = clock = FrozenClock()
    await send(a, fake, "start")
    mid = a.turn["status_message_id"]
    a.put(t.TurnStarted(session_id="native", turn_id="turn1", model="m"))
    await a.inbox.join()  # an edit now: the next non-final one waits a minute
    a.completion = t.TurnCompleted(
        session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED
    )  # its answer waits for delivery (§7.8.2)
    await a.status("backend reconnecting")
    assert mid in a.poster.held and "Backend reconnecting" not in fake.messages[mid]["content"]
    await a.status()  # the summary, as a retry renders it: at once, in place of the held edit
    assert not a.poster.held and fake.messages[mid]["content"].startswith("✅ **Done** · ")
    clock.advance(GAP)
    await asyncio.sleep(0)
    assert fake.messages[mid]["content"].startswith("✅ **Done** · ")


def step(n: int) -> t.ItemStarted:
    item = t.ItemInfo(item_id=f"c{n}", kind=t.ItemKind.COMMAND, status=t.ItemStatus.IN_PROGRESS,
                      title=f"step {n}")  # fmt: skip
    return t.ItemStarted(session_id="native", turn_id="turn1", item=item)


async def test_a_slow_first_action_gets_its_early_view_at_the_next_look(actor):
    """#755's e2e (scenarios 3 and 4): a CLI slow to start reports its model at once, its effort
    after 30 s and its first action only at 100 s. The model's edits don't count as the early
    view: the first look that finds an action, at 120 s, shows it, and the next periodic
    refresh comes about `edit_interval` later, not six minutes into the turn."""
    a, fake, _backend = actor
    clock, sent = await on_a_still_clock(a)
    await send(a, fake, "think, then sleep 300")
    mid, start = a.turn["status_message_id"], a.turn["started_at"]
    clock.advance(start - clock.now)
    await later(a, clock, 1)
    a.put(t.TurnStarted(session_id="native", turn_id="turn1", model="m"))
    await a.inbox.join()
    await later(a, clock, 29)
    a.put(t.TurnStarted(session_id="native", turn_id="turn1", model="m", effort="high"))
    await a.inbox.join()
    for _ in range(7):
        await later(a, clock, 10)  # to 100 s
    # The model at once, then the effort, held to its gap (61 s; the still clock moves 10 s at a
    # time, so it goes out at 70 s)
    assert [round(w - start) for w, _ in sent[mid]] == [1, 70]
    assert all("0 actions" in body for _, body in sent[mid])
    a.put(step(1))
    await a.inbox.join()
    for n in range(2, 33):
        await later(a, clock, 10)  # a new action every 10 s, to 410 s
        a.put(step(n))
        await a.inbox.join()
    await later(a, clock, 10)  # 420 s
    times = [round(w - start) for w, _ in sent[mid]]
    assert times == [1, 70, 130, 420]  # the early view (its look at 120 s, held to its gap)
    assert "step 1" in sent[mid][2][1] and "step 32" in sent[mid][3][1]


async def test_a_turn_with_no_action_gets_no_periodic_edit(actor):
    """#754: a turn whose agent does nothing visible for four minutes gets no periodic edit,
    however many looks pass; its first action is shown at the next look."""
    a, fake, _backend = actor
    clock, sent = await on_a_still_clock(a)
    await send(a, fake, "think for a long time")
    mid, start = a.turn["status_message_id"], a.turn["started_at"]
    clock.advance(start - clock.now)
    for _ in range(24):
        await later(a, clock, 10)  # 240 s: looks at 60, 90, … 240
    assert mid not in sent
    await later(a, clock, 5)
    a.put(step(1))
    await a.inbox.join()
    await later(a, clock, 25)  # the look at 270 s
    assert [round(w - start) for w, _ in sent[mid]] == [270] and "step 1" in sent[mid][0][1]


async def test_a_model_changed_in_the_turn_gets_no_edit_of_its_own(actor):
    """#1941: the next edit that comes anyway shows it, the turn's summary at the latest."""
    a, fake, _backend = actor
    clock, sent = await on_a_still_clock(a)
    await send(a, fake, "factor this")
    mid, start = a.turn["status_message_id"], a.turn["started_at"]
    clock.advance(start - clock.now)
    await later(a, clock, 1)
    a.put(t.TurnStarted(session_id="native", turn_id="turn1", model="m", effort="high"))
    await a.inbox.join()
    await later(a, clock, 99)
    a.put(t.TurnStarted(session_id="native", turn_id="turn1", moved="changed by Codex to `n`"))
    await a.inbox.join()
    for _ in range(14):
        await later(a, clock, 10)  # looks to 240 s
    assert [round(w - start) for w, _ in sent[mid]] == [1]
    a.put(step(1))
    await a.inbox.join()
    await later(a, clock, 30)
    assert [round(w - start) for w, _ in sent[mid]] == [1, 270]
    assert "` m `, changed by Codex to `n` · effort ` high `" in sent[mid][1][1].split("\n")[0]


async def test_an_outage_retries_a_pending_summary_at_most_once_a_gap(actor):
    """Review round 2 of #755: Zulip goes away as the turn completes, for ten minutes. Each try
    of the summary may have landed, so each counts towards the cap: the looks try it again a
    gap apart at the earliest, well under the cap, not at every look (30 s)."""
    a, fake, _backend = actor
    clock, sent = await on_a_still_clock(a)
    await send(a, fake, "one step, then done")
    mid, start = a.turn["status_message_id"], a.turn["started_at"]
    clock.advance(start - clock.now)
    a.put(step(1))
    await a.inbox.join()
    for _ in range(10):
        await later(a, clock, 10)  # 100 s: the early view at 60 s
    shown = len(sent[mid])
    fake.offline = True
    a.put(t.TurnCompleted(session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED))
    await a.inbox.join()
    assert a.completion  # its answer waits for Zulip
    for _ in range(60):
        await later(a, clock, 10)  # ten minutes of looks
    tries = [w - start for w, _ in sent[mid][shown:]]
    assert tries[0] == 100 and all(b - a >= GAP for a, b in pairwise(tries)), tries
    assert len(tries) <= 11 and a.poster.client.edit_bounds.edits(mid) < MAX_EDITS - 1


async def test_a_change_to_the_first_line_alone_makes_no_edit_at_a_look(actor):
    """#754: a look refreshes for the actions, plan or notes only. The state, model and effort
    on the first line have edits of their own; a state set without one (as `_run` sets `error`)
    makes no edit at a look."""
    a, fake, _backend = actor
    clock, sent = await on_a_still_clock(a)
    await send(a, fake, "start")
    mid, start = a.turn["status_message_id"], a.turn["started_at"]
    clock.advance(start - clock.now)
    a.state(state="error")
    for _ in range(12):
        await later(a, clock, 10)  # looks at 60, 90 and 120 s
    assert "Error" in a.status_text().splitlines()[0] and mid not in sent


async def test_a_turn_whose_completion_is_queued_is_ended_for_a_stop_and_held_commands(actor):
    """Codex round 2 on #1208: recovery keeps a turn whose `TurnCompleted` waits in the inbox
    (#1079), but it has ended. A 🛑 for it (a turn-specific `!stop`) is dropped, never the stop
    of a newer turn a terminal client runs, which Codex's `interrupt` would reach; and a held
    `!model` waits for a prompt sent before it, as with no turn (`due`)."""
    a, fake, backend = actor
    await send(a, fake, "first")
    assert a.turn["native_turn_id"] == "turn1"
    a.queued_ends["turn1"] = 1  # its completion queued behind what runs now
    await a.command("!stop", turn_id="turn1")
    backend.interrupt.assert_not_awaited()
    earlier = await a.poster.client.send(1, "topic", "a prompt held before it")
    a.store.hold("s", earlier, "Tester", "a prompt held before it")
    later = await a.poster.client.send(1, "topic", "!model gpt-x")
    a.deferred.append(("!model gpt-x", Delivery(later, 20, "Tester", "!model gpt-x")))
    assert a.due() is None  # the earlier prompt first, as after the turn's end
    del a.queued_ends["turn1"]
    assert a.due() is not None  # a running turn: the command needn't wait (it may be its stop)
    a.deferred.clear()


async def test_a_typed_stop_or_a_stop_timeout_leaves_a_turn_whose_completion_is_queued(actor):
    """#1227: a turn whose `TurnCompleted` waits in the inbox has ended. A typed `!stop` held
    over the reopen, which carries no turn id, goes where one with no turn goes (`stop_idle`),
    never to `interrupt`, which Codex gives the thread's active turn, a terminal client's newer
    one; and a stop timeout queued before that completion posts no "No stop confirmation"."""
    a, fake, backend = actor
    await send(a, fake, "first")
    assert a.turn["native_turn_id"] == "turn1"
    a.queued_ends["turn1"] = 1  # its completion queued behind what runs now
    await a.command("!stop")
    backend.interrupt.assert_not_awaited()
    assert [m["content"] for m in fake.messages.values()][-1] == "No turn is running."
    await a.handle(StopTimeout("turn1"))
    contents = "\n".join(m["content"] for m in fake.messages.values())
    assert "No stop confirmation" not in contents and a.row["state"] != "error"
    assert a.unconfirmed_turn is None and a.turn["native_turn_id"] == "turn1"
    del a.queued_ends["turn1"]
