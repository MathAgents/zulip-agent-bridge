"""A completion's delivery after #1329 (#1385; SPEC §4.6, §4.8, §6.3, §7.4): its answer rendered
once, its later messages each posted once by a recorded id, the turn's own sender in every
mention at its end, and an answer of NULs and blanks taken for none. The `actor` rig of
`test_session.py`: one `SessionActor` on the fake Zulip, which refuses a blank message as Zulip
does."""

from __future__ import annotations

import asyncio
import contextlib
import json
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import pytest
from test_fork import OWNER
from test_fork import restarts as restarts
from test_session import actor as actor
from test_session import auth_failed, login_line, new_posts, refuse_first, send, status_replies
from websockets.exceptions import ConnectionClosed

from zab.core import types as t
from zab.core.session import Delivery, Reopen, SessionActor, StopTimeout
from zab.render.markdown import MarkdownRenderer
from zab.zulip.client import ZulipError

pytestmark = pytest.mark.integration

PARTS = ["part one", "part two", "part three"]
DIFF = t.DiffResult(
    files_changed=1, insertions=1, deletions=0, patch="+x", stat="1 file", changed=("a.py",)
)


def completion(kind: str, text: str | None = "an answer") -> t.TurnCompleted:
    """A completion of each kind: `completed`, `interrupted`, `failed` (not on sign-in), `auth`."""
    if kind == "auth":
        return auth_failed(text)
    status = t.TurnStatus.FAILED if kind == "failed" else t.TurnStatus(kind)
    error = t.ErrorInfo(kind=t.ErrorKind.OTHER, message="boom") if kind == "failed" else None
    return t.TurnCompleted(
        session_id="native", turn_id="turn1", status=status, final_text=text, error=error
    )


async def started(a, fake, backend) -> None:
    """A turn whose end posts every later message: a diff (a file changed since its snapshot)
    and the `turn …` ping (`mention_after` 0), or the login line after an answer."""
    backend.kind = "claude"
    await send(a, fake, "first")
    a.turn["start_snapshot"] = '{"ref":"before"}'
    a.store.update("turns", {"id": a.turn["id"]}, start_snapshot=a.turn["start_snapshot"])
    a.manager.diff.return_value = DIFF
    a.mention_after = 0
    a.renderer.render_agent_text = AsyncMock(return_value=list(PARTS))


def later(a, kind: str, posted: list[str]) -> None:
    """The messages after the answer's parts, each once: the diff, then the ping or the line."""
    status = "failed" if kind == "failed" else kind
    last = login_line(a, "claude") if kind == "auth" else f"@**Tester|20** turn {status}"
    assert len(posted) == 2 and posted[0].startswith("Changes: 1 file"), posted
    assert posted[1] == last


PENDING = "Answer delivery is pending; use !status to retry."


@pytest.mark.parametrize("kind", ["completed", "interrupted", "failed", "auth"])
@pytest.mark.parametrize("retry", ["more", "fewer", "raises"])
async def test_a_retry_posts_the_parts_of_the_first_render(actor, kind, retry):
    """#1385 item 1: Zulip refuses the answer's second part; the retry's renderer would give
    more parts, fewer, or fail. The retry posts the parts the first render kept, then each
    later message once, and the turn settles."""
    a, fake, backend = actor
    await started(a, fake, backend)
    refuse_first(a, "part two")
    before = set(fake.messages)
    await a.complete(completion(kind))
    assert a.store.rows("turns")[0]["state"] == "delivery_pending"
    render = a.renderer.render_agent_text
    render.reset_mock()
    if retry == "more":
        render.return_value = [*PARTS, "part four"]
    elif retry == "fewer":
        render.return_value = ["part one, shorter"]
    else:
        render.side_effect = RuntimeError("render failure")
    await a.complete(a.completion)
    render.assert_not_called()
    posted = [p for p in new_posts(fake, before) if p != a.note(PENDING)]
    assert posted[:3] == PARTS
    later(a, kind, posted[3:])
    assert a.turn is None and a.store.rows("turns")[0]["state"] == completion(kind).status.value
    assert a.store.get(f"answer_parts:{a.store.rows('turns')[0]['id']}") is None


async def test_a_refused_login_line_goes_out_at_a_retry_that_cant_render(actor):
    """#1385 item 1: every part delivered and the line refused; the retry posts the line with no
    render, which fails now, and the turn settles."""
    a, fake, backend = actor
    await started(a, fake, backend)
    refuse_first(a, login_line(a, "claude"))
    before = set(fake.messages)
    await a.complete(auth_failed("an answer"))
    a.renderer.render_agent_text.side_effect = RuntimeError("render failure")
    await a.complete(a.completion)
    *first, line = new_posts(fake, before)
    assert first[:3] == PARTS and first[3].startswith("Changes: 1 file")
    assert first[4:] == [a.note(PENDING)] and line == login_line(a, "claude")
    assert a.turn is None and a.store.rows("turns")[0]["state"] == "failed"


@pytest.mark.parametrize("kind", ["failed", "auth"])
@pytest.mark.parametrize("retry", ["longer", "raises"])
async def test_a_second_publish_after_every_message_posts_nothing(actor, kind, retry):
    """#1385 item 1: a stop after the last message's id is recorded and before the turn settles
    (`complete()`'s `finally`): recovery publishes again, and posts nothing, whatever a render
    would give now: neither a part, nor the diff, the ping or the line."""
    a, fake, backend = actor
    await started(a, fake, backend)
    event = completion(kind)
    a.completion = event
    await a.publish_completion(event)
    before = set(fake.messages)
    if retry == "longer":
        a.renderer.render_agent_text.return_value = [*PARTS, "part four"]
    else:
        a.renderer.render_agent_text.side_effect = RuntimeError("render failure")
    await a.publish_completion(event)
    assert new_posts(fake, before) == []


async def test_another_completion_of_the_turn_is_rendered_anew(actor):
    """The parts kept are a completion's own: a stop's note that Zulip refused, then the turn's
    real completion, posts the real answer (#1385)."""
    a, fake, _ = actor
    await send(a, fake, "first")
    refuse_first(a, a.note("No stop confirmation"))
    a.put(StopTimeout("turn1"))
    await a.inbox.join()
    assert a.store.rows("turns")[0]["state"] == "delivery_pending"
    before = set(fake.messages)
    await a.complete(completion("completed", "the real answer"))
    assert new_posts(fake, before) == ["the real answer"]


@pytest.mark.parametrize("late", ["a-note-more", "no-text"])
async def test_a_later_text_of_the_turn_takes_up_the_parts_kept(actor, late):
    """Codex round 4 on #1425: recovery delivers a turn from the backend's summary; Zulip takes
    part one and refuses part two. The turn's own `TurnCompleted` then comes, with another
    text (a sub-agent's note appended, or none after a reconnect). It is no stop's note: the
    retry posts part two of the first render, then the diff and the ping, never part one
    again nor "(no final message)"."""
    a, fake, backend = actor
    await started(a, fake, backend)
    refuse_first(a, "part two")
    await a.complete(completion("completed", "the summary's answer"))
    assert a.store.rows("turns")[0]["state"] == "delivery_pending"
    a.renderer.render_agent_text.reset_mock()
    note = "\n\n_A sub-agent is still running._"
    text = "the summary's answer" + note if late == "a-note-more" else None
    before = set(fake.messages)
    await a.complete(completion("completed", text))
    a.renderer.render_agent_text.assert_not_called()
    posted = new_posts(fake, before)
    assert posted[:2] == PARTS[1:]
    later(a, "completed", posted[2:])
    assert a.turn is None


def restarted(a, backend) -> SessionActor:
    """The actor a restart makes of the store, as `BotBridge.make_actor` does."""
    return SessionActor(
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
        mention_after=a.mention_after,
    )


@pytest.mark.parametrize("restart", [False, True], ids=["live", "after-a-restart"])
async def test_the_real_completion_after_a_stop_note_is_delivered_afresh(actor, restart):
    """Codex round 1 on #1425: a stop's note is posted, with no change to show, and Zulip
    refuses the long turn's ping, so the turn waits with the note's id and its diff recorded.
    The real completion, live or a restart's from the backend's summary, posts its own answer
    from its first part, then its diff, then its own ping: none is taken for the note's."""
    from zab.core.recovery import recover

    a, fake, backend = actor
    await started(a, fake, backend)
    a.renderer.render_agent_text = AsyncMock(side_effect=lambda text, context: [text])
    a.manager.diff.return_value = t.DiffResult(
        files_changed=0, insertions=0, deletions=0, stat="", patch=""
    )
    refuse_first(a, "@**Tester|20** turn interrupted")
    a.put(StopTimeout("turn1"))
    await a.inbox.join()
    turn_id = a.turn["id"]
    assert a.store.rows("turns")[0]["state"] == "delivery_pending"
    assert a.store.get(f"diff_message:{turn_id}") == 0  # the note's: nothing changed then
    a.manager.diff.return_value = DIFF
    before = set(fake.messages)
    if restart:
        await a.close()
        a = restarted(a, backend)
        summary = t.TurnSummary(
            turn_id="turn1", status=t.TurnStatus.COMPLETED, final_text="the real answer"
        )
        info = t.SessionInfo(
            native_id="native",
            cwd=a.row["workspace"],
            settings=t.SessionSettings(),
            resume_hint="resume",
            last_turn=summary,
        )
        await recover(a, info)
    else:
        await a.complete(completion("completed", "the real answer"))
    posted = new_posts(fake, before)
    assert posted[0] == "the real answer" and posted[1].startswith("Changes: 1 file")
    assert posted[2:] == ["@**Tester|20** turn completed"]
    assert a.turn is None and a.store.rows("turns")[0]["state"] == "completed"
    if restart:
        await a.close()


@pytest.mark.parametrize("refused", ["fallback", "ping"])
async def test_a_fallback_gives_way_only_while_nothing_of_it_is_posted(actor, refused):
    """Codex round 1 on #1425: the render fails (a long answer's upload, say), and its fallback
    is kept. Zulip refuses the fallback too: the retry renders again, and posts the answer
    once the render succeeds, never the fallback of an outage that has passed. Once the
    fallback is posted, the retry keeps to it, and posts only what is left (the ping)."""
    a, fake, backend = actor
    await started(a, fake, backend)
    a.renderer.render_agent_text.side_effect = RuntimeError("upload failed")
    fallback = a.note("Unable to format this answer. View it in the terminal.")
    refuse_first(a, fallback if refused == "fallback" else "@**Tester|20** turn")
    await a.complete(completion("completed"))
    assert a.store.rows("turns")[0]["state"] == "delivery_pending"
    a.renderer.render_agent_text.side_effect = None
    before = set(fake.messages)
    await a.complete(a.completion)
    posted = new_posts(fake, before)
    if refused == "fallback":
        assert posted[:3] == PARTS
        later(a, "completed", posted[3:])
    else:
        assert posted == ["@**Tester|20** turn completed"]
    assert a.turn is None and a.store.rows("turns")[0]["state"] == "completed"


@pytest.mark.parametrize("refused", ["part", "fallback"])
async def test_a_short_turn_stays_short_at_a_retry_after_a_restart(actor, refused):
    """Codex round 1 on #1425: `complete()` writes `ended_at` at each try, so after a restart the
    row of a turn whose delivery waited reads as long as the wait. Whether it is long was
    decided at its first render, by its own duration: a ten-second turn gets no `turn
    completed` mention however late the retry. Also when that render failed and Zulip refused
    its fallback, which a new render replaces (Codex round 2)."""
    a, fake, backend = actor
    await started(a, fake, backend)
    a.mention_after = 120
    if refused == "fallback":
        a.renderer.render_agent_text.side_effect = RuntimeError("upload failed")
        refuse_first(a, a.note("Unable to format this answer."))
    else:
        refuse_first(a, "part two")
    await a.complete(completion("completed"))
    turn = a.store.rows("turns")[0]
    assert turn["state"] == "delivery_pending"
    # a later try that failed too, ten minutes on, as `complete()`'s `finally` writes it
    a.store.update("turns", {"id": turn["id"]}, ended_at=turn["started_at"] + 600)
    await a.close()
    a = restarted(a, backend)
    a.renderer.render_agent_text.side_effect = None
    before = set(fake.messages)
    try:
        await a.complete(a.completion)
        posted = new_posts(fake, before)
        left = PARTS[1:] if refused == "part" else PARTS
        assert posted[:-1] == left and posted[-1].startswith("Changes: 1 file")
        assert a.turn is None
    finally:
        await a.close()


async def test_a_blank_part_is_left_out(actor):
    """A part Zulip would refuse, blank or NULs the renderer dropped, between two that aren't:
    left out, and the turn settles (#1385)."""
    a, fake, backend = actor
    await started(a, fake, backend)
    a.renderer.render_agent_text.return_value = ["part one", " \n", "part three"]
    a.mention_after = 3600
    before = set(fake.messages)
    await a.complete(completion("completed"))
    posted = new_posts(fake, before)
    assert posted[:2] == ["part one", "part three"] and posted[2].startswith("Changes: 1 file")
    assert a.turn is None and a.store.rows("turns")[0]["state"] == "completed"


@pytest.mark.parametrize("restart", [True, False], ids=["restart", "new-queue"])
async def test_a_part_over_a_lower_limit_is_split_again(actor, restart):
    """Codex rounds 3 and 4 on #1425: two parts of 7,000 characters, the second refused; Zulip's
    limit is now 5,000, read at a restart or by a new event queue, which leaves the actor's
    context as it was. The part left is split to it, as the renderer splits, and the turn
    settles: the client would refuse the part kept as it was, at every retry. The part
    posted isn't posted again."""
    a, fake, backend = actor
    await started(a, fake, backend)
    a.mention_after = 3600
    long_parts = ["A" * 7000, "B" * 7000]
    a.renderer.render_agent_text.return_value = long_parts
    refuse_first(a, "B")
    await a.complete(completion("completed"))
    assert a.store.rows("turns")[0]["state"] == "delivery_pending"
    a.poster.client.limits["max_message_length"] = 5000
    if restart:
        await a.close()
        a.context = replace(a.context, max_message_length=5000)
        a = restarted(a, backend)
    before = set(fake.messages)  # else a new event queue read it: the actor's context hasn't
    try:
        await a.complete(a.completion)
        posted = new_posts(fake, before)
        *split, diff = posted
        assert len(split) == 2 and all(len(p) <= 4800 for p in split)
        assert "".join(p.split("\n")[0] for p in split) == long_parts[1]
        assert diff.startswith("Changes: 1 file") and a.turn is None
    finally:
        await a.close()


async def test_the_real_completion_is_long_when_the_notes_status_was_refused(actor, monkeypatch):
    """Codex round 3 on #1425: a stop's note 30 s into the turn, whose status edit Zulip
    refuses, so nothing of the note is rendered; the real completion comes two minutes later.
    It is another completion, as the note's record says, and the turn ended then: 150 s,
    past `mention_after` (120 s), so its end mentions the turn's sender."""
    import time

    from zab.core import session

    a, fake, backend = actor
    await started(a, fake, backend)
    a.mention_after = 120
    a.turn["started_at"] = time.time() - 30
    original = a.status

    async def status(*args, **kwargs):  # the note's: refused, as by Zulip's 502
        a.status = original
        raise ZulipError("SERVER_ERROR", 502)

    a.status = status
    a.put(StopTimeout("turn1"))
    await a.inbox.join()
    assert a.store.rows("turns")[0]["state"] == "delivery_pending"

    class Later:  # two minutes on, for the session's clock alone
        def __getattr__(self, name):
            return getattr(time, name)

        def time(self):
            return time.time() + 120

    monkeypatch.setattr(session, "time", Later())
    before = set(fake.messages)
    await a.complete(completion("completed", "the real answer"))
    posted = new_posts(fake, before)
    assert posted[-1] == "@**Tester|20** turn completed" and a.turn is None


async def test_a_turns_row_and_its_senders_name_are_written_together(actor, monkeypatch):
    """Codex round 3 on #1425: the turn's row and the name kept with its `sender_id` are one
    write. Here the name's write fails, and the row isn't there either; before, the row was
    written first, and a restart between the two found it without the name."""
    import sqlite3

    a, fake, backend = actor
    original = a.store.set

    def set_(key, value):
        if key.startswith("turn_sender:"):
            raise sqlite3.OperationalError("database or disk is full")
        return original(key, value)

    monkeypatch.setattr(a.store, "set", set_)
    await send(a, fake, "first")
    backend.start_turn.assert_awaited_once()
    assert a.store.rows("turns") == [] and a.turn is None


# ------------------------------------------------------------------- what #1425 left (#1442)


@pytest.mark.parametrize("summary", ["completed", "failed"])
@pytest.mark.parametrize("restart", [False, True], ids=["live", "after-a-restart"])
async def test_a_sign_in_failure_after_a_recovered_summary_posts_its_line(actor, summary, restart):
    """#1442 item 2: recovery delivers a turn from the backend's summary, which doesn't say
    `AUTH`; Zulip takes part one and refuses part two. The turn's own completion then comes, a
    sign-in failure: it posts part two as it was rendered, then the diff and the `!login`
    line, whose mention is the turn's one. Also when the parts left wait over a restart."""
    a, fake, backend = actor
    await started(a, fake, backend)
    refuse_first(a, "part two")
    before = set(fake.messages)
    await a.complete(completion(summary))
    assert a.store.rows("turns")[0]["state"] == "delivery_pending"
    if restart:
        await a.close()
        a = restarted(a, backend)
    await a.complete(auth_failed("an answer"))
    posted = [p for p in new_posts(fake, before) if p != a.note(PENDING)]
    assert posted[:3] == PARTS
    later(a, "auth", posted[3:])
    assert a.turn is None and a.store.rows("turns")[0]["state"] == "failed"
    if restart:
        await a.close()


async def test_a_refused_login_note_is_not_followed_by_the_line(actor):
    """#1442 item 2, its other side: the parts kept are the login line itself, of a sign-in
    failure without an answer. A later completion without one posts them, and no second line."""
    a, fake, backend = actor
    backend.kind = "claude"
    await send(a, fake, "first")
    note = login_line(a, "claude").replace("@**Tester|20** ", "")
    refuse_first(a, note)
    await a.complete(auth_failed(None))
    before = set(fake.messages)
    await a.complete(auth_failed("\x00"))
    assert new_posts(fake, before) == [note] and a.turn is None


async def stop_note(a) -> None:
    """`!stop` without a confirmation from the backend in 30 s: the bridge's own note."""
    a.put(StopTimeout("turn1"))
    await a.inbox.join()


@pytest.mark.parametrize("killed_at", ["first-part", "part-two"])
async def test_a_kill_while_the_answer_after_a_settled_note_goes_out_keeps_it(actor, killed_at):
    """#1442 item 3: a stop's note went out and settled the turn; the bridge is killed while it
    delivers the real completion. The restart takes the turn up again and posts what is left
    of the answer, then its diff and its ping, and nothing of the turn stays in the store."""
    a, fake, backend = actor
    await started(a, fake, backend)
    a.renderer.render_agent_text = AsyncMock(
        side_effect=lambda text, context: list(PARTS) if text == "an answer" else [text]
    )
    await stop_note(a)
    assert a.turn is None and a.store.rows("turns")[0]["state"] == "interrupted"
    turn_id = a.store.rows("turns")[0]["id"]
    original, target = a.post, PARTS[0] if killed_at == "first-part" else PARTS[1]

    async def post(content, *args):
        if content == target:  # as a kill: `complete()` writes nothing more
            raise asyncio.CancelledError
        return await original(content, *args)

    a.post = post
    before = set(fake.messages)
    with pytest.raises(asyncio.CancelledError):
        await a.complete(completion("completed"))
    row = a.store.rows("turns")[0]
    assert row["state"] == "delivery_pending"
    await a.close()
    a = restarted(a, backend)
    try:
        assert a.turn and a.completion
        await a.complete(a.completion)
        posted = new_posts(fake, before)
        assert posted[:3] == PARTS
        later(a, "completed", posted[3:])
        assert a.store.rows("turns")[0]["state"] == "completed"
        left = [key for (key,) in a.store.db.execute("SELECT key FROM kv").fetchall()]
        assert not [key for key in left if key.endswith(f":{turn_id}") and "turn_tokens" not in key]
    finally:
        await a.close()


@pytest.mark.parametrize("how", ["status", "readonly"])
async def test_a_stop_note_that_waited_leaves_the_turn_to_its_real_completion(actor, how):
    """#1442 item 4: Zulip refused a stop's note, and `!status`, or the retry of a session whose
    card moved to a public channel and back, delivers it. The turn stays unconfirmed, its slot
    held, and the session in error; the reply says to send `!status` again. The real
    completion then posts its answer and settles the turn, and the session is idle."""
    a, fake, _ = actor
    await send(a, fake, "first")
    refuse_first(a, a.note("No stop confirmation"))
    await stop_note(a)
    assert a.store.rows("turns")[0]["state"] == "delivery_pending"
    if how == "status":
        note, reply = await status_replies(a, fake)
        assert note == a.note("No stop confirmation after 30 seconds.")
        assert reply.startswith(
            "⚠️ Error: session needs recovery; use !status again · pending answer delivery retried"
        )
        assert a.row["state"] == "error"
    else:

        async def moved(session_id: str) -> None:  # a post finds the card in a public channel
            a.row["state"] = "readonly"

        a.confirm_location = moved
        a.put(t.Notice(level="warning", message="a notice", session_id="native"))
        await a.inbox.join()
        a.confirm_location, a.row["state"] = None, "error"  # and back in the private one
    assert a.turn is None and a.completion is None and a.unconfirmed_turn and a.slots.locked()
    before = set(fake.messages)
    await a.complete(completion("completed", "the real answer"))
    assert new_posts(fake, before) == ["the real answer"]
    assert a.store.rows("turns")[0]["state"] == "completed"
    assert a.row["state"] == "idle" and not a.slots.locked()


# The rows of the case table on #1442 (Dec 23): the real answer after a stop's note

USAGE = t.TokenUsage(input_tokens=5, output_tokens=2, total_tokens=7)


def snapshot(a, text: str | None = None, **values) -> t.SessionInfo:
    """The backend's snapshot; with `text`, its last ended turn is turn1, which answered so."""
    if text is not None:
        values["last_turn"] = t.TurnSummary(
            turn_id="turn1", status=t.TurnStatus.COMPLETED, final_text=text, usage=USAGE
        )
    return t.SessionInfo(
        native_id="native",
        cwd=a.row["workspace"],
        settings=t.SessionSettings(),
        resume_hint="resume",
        **values,
    )


async def settled(a) -> None:
    for _ in range(3):  # a held message's turn begins: the slot's task, then `begin`
        await a.inbox.join()
        await asyncio.sleep(0)


@pytest.mark.parametrize("note", ["note-out", "note-refused"])
@pytest.mark.parametrize(
    ("probe", "answer"),
    [("status", "queued"), ("status", "snapshot"), ("reconnect", "queued"),
     ("reconnect", "snapshot")],
    ids=["row-3", "row-4", "row-6-queued", "row-6-snapshot"],
)  # fmt: skip
async def test_rows_3_4_and_6_an_idle_backend_doesnt_drop_the_answer(actor, probe, answer, note):
    """After a stop's note, delivered or refused by Zulip, `!status` or a reconnect finds the
    backend idle, the turn's completion queued behind the probe or its answer in the snapshot
    alone: the note is posted, then the answer, once, also when the completion follows the
    snapshot. The turn's tokens are counted once, and a message held since runs after it."""
    a, fake, backend = actor
    backend.kind = "codex"  # one the token log counts
    await send(a, fake, "first")
    if note == "note-refused":
        refuse_first(a, a.note("No stop confirmation"))
    before = set(fake.messages)
    await stop_note(a)
    await send(a, fake, "second")
    own = replace(completion("completed", "the real answer"), usage=USAGE)

    async def open_session(*_):
        if answer == "queued":
            a.put(own)
            return snapshot(a)
        return snapshot(a, "the real answer")

    backend.open_session = AsyncMock(side_effect=open_session)
    if probe == "status" and a.completion:
        a.put(("!status",))  # posts the note, and asks for another
    a.put(("!status",) if probe == "status" else Reopen())
    await settled(a)
    if answer == "snapshot":
        a.put(own)
        await settled(a)
    posted = new_posts(fake, before)
    note_at = posted.index(a.note("No stop confirmation after 30 seconds."))
    assert posted.count("the real answer") == 1 and posted.index("the real answer") > note_at
    assert [row["state"] for row in a.store.rows("turns")] == ["completed", "running"]
    assert a.unconfirmed_turn is None and a.turn["native_turn_id"] == "turn2"
    assert a.row["state"] == "running" and a.slot_owned
    assert len(a.store.db.execute("SELECT * FROM turn_usage").fetchall()) == 1


async def test_row_4_an_answer_zulip_refuses_waits_for_a_retry(actor):
    """The snapshot's answer after a stop's note, refused by Zulip: it waits as any answer does,
    the session in error, and the next `!status` posts it."""
    a, fake, backend = actor
    await send(a, fake, "first")
    await stop_note(a)
    refuse_first(a, "the real answer")
    backend.open_session = AsyncMock(return_value=snapshot(a, "the real answer"))
    await status_replies(a, fake)
    assert a.completion and a.turn and a.row["state"] == "error"
    assert a.store.rows("turns")[0]["state"] == "delivery_pending"
    assert "the real answer" in await status_replies(a, fake)
    assert a.turn is None and a.row["state"] == "idle"


@pytest.mark.parametrize("refused", ["status", "part"])
async def test_row_14_a_stop_timeout_doesnt_replace_an_answer_that_waits(actor, refused):
    """Zulip refuses the real completion's status edit, or its answer, and the stop's 30 s ended
    behind it in the queue: no note, and the retry posts the answer and settles the turn as it
    ended."""
    a, fake, _ = actor
    await send(a, fake, "first")
    before = set(fake.messages)
    if refused == "part":
        refuse_first(a, "the real answer")
    else:
        original = a.status

        async def status(*args, **kwargs):
            a.status = original
            raise ZulipError("SERVER_ERROR", 502)

        a.status = status
    a.put(completion("completed", "the real answer"))
    await stop_note(a)
    assert a.completion.final_text == "the real answer" and a.unconfirmed_turn is None
    a.put("redeliver")
    await a.inbox.join()
    assert new_posts(fake, before) == [a.note(PENDING), "the real answer"]
    assert a.store.rows("turns")[0]["state"] == "completed" and a.row["state"] == "idle"


async def test_row_20_a_second_stops_timeout_posts_a_note_zulip_refused(actor):
    """A stop's note that waits is no answer: the 30 s of a second `!stop` post it, as before."""
    a, fake, _ = actor
    await send(a, fake, "first")
    refuse_first(a, note := a.note("No stop confirmation after 30 seconds."))
    await stop_note(a)
    before = set(fake.messages)
    await stop_note(a)
    assert new_posts(fake, before) == [note] and a.unconfirmed_turn and a.slots.locked()


def mark(a):
    """What the store keeps of a turn that a stop's note settled, for a restart."""
    return a.store.get("unconfirmed_turn:s")


@pytest.mark.parametrize("end", ["snapshot", "queued-too"])
async def test_row_8_the_answer_comes_before_a_terminals_turn_is_taken_up(actor, end):
    """`!status` after a stop's note finds a terminal's turn running and the stopped one ended,
    its own completion perhaps queued behind the probe: its answer is posted from the snapshot,
    once, then the terminal's turn is followed."""
    a, fake, backend = actor
    await send(a, fake, "first")
    await stop_note(a)
    before = set(fake.messages)

    async def open_session(*_):
        if end == "queued-too":
            a.put(completion("completed", "the real answer"))
        return snapshot(a, "the real answer", active_turn_id="terminal")

    backend.open_session = AsyncMock(side_effect=open_session)
    a.put(("!status",))
    await settled(a)
    answer, *rest = new_posts(fake, before)
    assert answer == "the real answer" and answer not in rest
    assert [row["state"] for row in a.store.rows("turns")] == ["completed", "running"]
    assert a.turn["native_turn_id"] == "terminal" and a.slot_owned and mark(a) is None


async def test_row_8_an_answer_zulip_refuses_doesnt_lose_the_terminals_turn(actor):
    """Codex round 1 on #1691: as row 8, and Zulip refuses the answer. Once the retry has posted
    it, the terminal's turn is taken up, before a message that waits begins one, and its own
    answer is posted. A retry that fails too asks the backend nothing, and neither does the
    note's own delivery, where Zulip refused that first."""
    a, fake, backend = actor
    await send(a, fake, "first")
    original, refused = a.post, [a.note("No stop"), a.note("No stop"), *["the real answer"] * 2]

    async def post(content, *args):
        if refused and content.startswith(refused[0]):
            refused.pop(0)
            raise ZulipError("SERVER_ERROR", 502)
        return await original(content, *args)

    a.post = post
    await stop_note(a)
    info = snapshot(a, "the real answer", active_turn_id="terminal")
    backend.open_session = AsyncMock(return_value=info)
    for event, looks in ((Reopen(), 1), (("!status",), 1), (("!status",), 2), ("redeliver", 2)):
        a.put(event)  # the note refused, then out; the answer refused twice
        await settled(a)
        assert backend.open_session.await_count == looks
    await send(a, fake, "second")
    assert not refused and a.completion and a.turn["native_turn_id"] == "turn1"
    before = set(fake.messages)
    a.put("redeliver")
    await settled(a)
    assert new_posts(fake, before)[0] == "the real answer"
    assert a.turn["native_turn_id"] == "terminal" and backend.start_turn.await_count == 1
    a.put(replace(completion("completed", "the terminal's answer"), turn_id="terminal"))
    await settled(a)
    assert "the terminal's answer" in new_posts(fake, before)
    assert a.turn["native_turn_id"] == "turn2"
    assert backend.open_session.await_count == 3  # one look after the answer


@pytest.mark.parametrize("kept", ["mark", "no-mark"])
async def test_row_9_a_restart_takes_up_the_turn_of_a_stop_note(actor, kept):
    """The bridge restarts after a stop's note, and the turn ended meanwhile: its answer is posted
    from the snapshot, with its diff and its sender's mention, and its row and the mark are
    settled. In a store of an earlier release, without the mark, nothing is posted, as before."""
    from zab.core.recovery import recover, session_spec

    a, fake, backend = actor
    await started(a, fake, backend)
    backend.kind = "codex"
    await stop_note(a)
    turn_id = a.store.rows("turns")[0]["id"]
    assert mark(a) == turn_id
    if kept == "no-mark":
        a.store.delete("unconfirmed_turn:s")
    a.release()
    await a.close()
    a = restarted(a, backend)
    before = set(fake.messages)
    try:
        owned = session_spec(a).settings.extra.get("owned_turn_ids")
        await recover(a, snapshot(a, "the real answer"))
        posted = new_posts(fake, before)
        assert a.row["state"] == "idle" and mark(a) is None and a.unconfirmed_turn is None
        if kept == "no-mark":
            assert posted == [] and owned is None
            assert a.store.rows("turns")[0]["state"] == "interrupted"
            return
        assert owned == ["turn1"]  # an approval it still waits for is shown (§8.6)
        assert posted[:3] == PARTS
        later(a, "completed", posted[3:])
        assert a.store.rows("turns")[0]["state"] == "completed" and not a.slots.locked()
    finally:
        await a.close()


async def test_row_9_a_turn_the_backend_doesnt_know_is_given_up(actor):
    """After such a restart the backend, idle, has no end of the turn (a Claude turn, which died
    with the bridge): the session is idle, nothing is posted, and the mark is gone."""
    from zab.core.recovery import recover

    a, fake, backend = actor
    await send(a, fake, "first")
    await stop_note(a)
    a.release()
    await a.close()
    a = restarted(a, backend)
    before = set(fake.messages)
    try:
        assert a.unconfirmed_turn
        await recover(a, snapshot(a))
        assert new_posts(fake, before) == [] and a.row["state"] == "idle"
        assert mark(a) is None and a.unconfirmed_turn is None
    finally:
        await a.close()


async def test_row_9_a_note_that_waits_leaves_its_turn_to_its_row(actor):
    """A restart with the note still refused: the turn's row waits, and takes it up; the mark,
    which would make its next completion a stop's note, goes."""
    a, fake, backend = actor
    await send(a, fake, "first")
    refuse_first(a, a.note("No stop confirmation"))
    await stop_note(a)
    assert mark(a) == a.turn["id"]
    await a.close()
    a = restarted(a, backend)
    try:
        assert a.turn and a.unconfirmed_turn is None and mark(a) is None
    finally:
        await a.close()


@pytest.mark.parametrize("stale", ["settled", "another-runs"])
async def test_row_9_a_stale_mark_is_dropped(actor, stale):
    """The mark counts only while its turn is as the note left it and no other turn is under way:
    not once an earlier release, which doesn't know the mark, delivered the turn's answer after
    a rollback, nor beside a terminal's turn that the bridge followed when it stopped."""
    from zab.core.recovery import recover

    a, fake, backend = actor
    await send(a, fake, "first")
    await stop_note(a)
    if stale == "settled":
        a.store.update("turns", {"native_turn_id": "turn1"}, state="completed")
    else:
        await recover(a, snapshot(a, active_turn_id="terminal"))
        assert mark(a) is not None and a.turn["native_turn_id"] == "terminal"
    await a.close()
    a = restarted(a, backend)
    try:
        assert a.unconfirmed_turn is None and mark(a) is None
    finally:
        await a.close()


async def test_row_13_a_kill_before_the_answers_first_write_keeps_the_mark(actor):
    """The bridge is killed as the real completion after a stop's note arrives, before the store
    has any of it: the restart still finds the turn unconfirmed."""
    a, fake, backend = actor
    await send(a, fake, "first")
    await stop_note(a)
    count, a.store.count_turn = a.store.count_turn, Mock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        await a.complete(completion("completed"))
    a.store.count_turn = count
    await a.close()
    a = restarted(a, backend)
    try:
        assert a.turn is None and a.unconfirmed_turn["native_turn_id"] == "turn1"
    finally:
        await a.close()


async def test_row_9_the_real_runtime_posts_a_codex_answer_after_a_restart(restarts):
    """Row 9 with the real `Runtime` and Codex backend: the turn runs on in the app-server after
    a stop's note and ends while the bridge is down; the next start posts its answer."""
    rig = await restarts("codex")
    runtime = await rig.start()
    rig.server.hold = True
    rig.fake.post_as(OWNER, "@**Test Bot** long job", "topic")
    async with asyncio.timeout(30):
        while not any(r["state"] == "running" for r in rig.store().rows("sessions")):  # noqa: ASYNC110
            await asyncio.sleep(0.02)
    (actor,) = runtime.bridges[0].actors.values()
    await actor.inbox.join()
    actor.put(StopTimeout(actor.turn["native_turn_id"]))
    await actor.inbox.join()
    assert "No stop confirmation after 30 seconds." in rig.posts("topic")[-1]
    native = actor.row["native_id"]
    await rig.stop()
    with contextlib.suppress(ConnectionClosed):  # the turn ends, then tells the bridge, gone
        await rig.server.finish(native, "the real answer")
    await rig.start()
    async with asyncio.timeout(30):
        while "the real answer" not in rig.posts("topic"):  # noqa: ASYNC110
            await asyncio.sleep(0.02)
    await rig.turns(1)
    assert [row["state"] for row in rig.store().rows("turns")] == ["completed"]


@pytest.mark.parametrize("summary", ["no-text", "renders-blank", "login-line"])
async def test_row_16_an_unposted_no_answer_gives_way_to_the_answer(actor, summary):
    """No stop: a snapshot without a text settles the turn, and Zulip refuses what stands for no
    answer, "(no final message)" or the `!login` line. The turn's own completion then brings
    the answer: it is posted in its place; what the first one did post, a diff before the
    line, isn't posted again."""
    a, fake, backend = actor
    await started(a, fake, backend)
    a.renderer.render_agent_text = AsyncMock(
        side_effect=lambda text, context: [] if text == "<!-- -->" else [text]
    )
    first, own = completion("completed", None), completion("completed", "the real answer")
    if summary == "renders-blank":
        first = completion("completed", "<!-- -->")
    if summary == "login-line":
        first, own = auth_failed(None), auth_failed("the real answer")
    refuse_first(a, line_only(a) if summary == "login-line" else "(no final message)")
    before = set(fake.messages)
    await a.complete(first)
    assert a.completion
    await a.complete(own)
    posted = [p.split(" (+")[0] for p in new_posts(fake, before) if p != a.note(PENDING)]
    if summary != "login-line":
        assert posted == ["the real answer", "Changes: 1 file", "@**Tester|20** turn completed"]
    else:
        assert posted == ["Changes: 1 file", "the real answer", login_line(a, "claude")]
    assert a.turn is None


async def test_row_16_what_was_rendered_from_a_text_or_posted_stays(actor):
    """Row 16's limits. A summary's own text that Zulip refused is posted as rendered, whatever
    the turn's completion says; and once "(no final message)" is out, an answer that comes after
    it isn't posted (left as it was), nor a part of it."""
    a, fake, backend = actor
    await started(a, fake, backend)
    refuse_first(a, PARTS[0])
    await a.complete(completion("completed", "the summary's text"))
    a.renderer.render_agent_text.return_value = ["another text"]
    before = set(fake.messages)
    await a.complete(completion("completed", "another text"))
    assert new_posts(fake, before)[:3] == PARTS and a.turn is None

    a.renderer.render_agent_text.return_value = ["(no final message)"]
    await send(a, fake, "second")
    refuse_first(a, "@**Tester|20** turn completed")
    await a.complete(replace(completion("completed", None), turn_id="turn2"))
    a.renderer.render_agent_text.return_value = list(PARTS)
    before = set(fake.messages)
    await a.complete(replace(completion("completed"), turn_id="turn2"))
    assert new_posts(fake, before) == ["@**Tester|20** turn completed"] and a.turn is None


@pytest.mark.parametrize("row", ["row-22", "row-21-note-refused"])
async def test_rows_21_and_22_a_detached_session_holds_no_slot_after_the_timeout(actor, row):
    """`!detach`, then the stop's 30 s end, or `!detach` while the refused note waits: nothing is
    posted, and the slot is free, not held until a completion that may never come."""
    a, fake, _ = actor
    await send(a, fake, "first")
    if row == "row-21-note-refused":
        refuse_first(a, a.note("No stop confirmation"))
        await stop_note(a)
    a.put(("!detach",))
    await a.inbox.join()
    before = set(fake.messages)
    if row == "row-22":
        assert a.slots.locked()  # the turn runs
        await stop_note(a)
    assert not a.slots.locked()
    a.put(completion("completed", "the real answer"))
    await a.inbox.join()
    assert new_posts(fake, before) == [] and not a.slots.locked()


async def test_the_diff_after_a_stop_note_names_a_bot_active_since(actor):
    """#1442 item 5: a stop's note posts its diff, no other bot having worked in the folder, and
    Zulip refuses its ping. Another bot's turn then starts there. The real completion's diff
    names that bot: the note's list isn't used again."""
    import time

    a, fake, backend = actor
    await started(a, fake, backend)
    refuse_first(a, "@**Tester|20** turn interrupted")
    await stop_note(a)
    assert a.store.get(f"diff_overlap:{a.turn['id']}") == []
    a.store.insert(
        "sessions",
        **{**a.row, "id": "peer", "bot": "other", "native_id": "n2", "card_message_id": 999},
    )
    a.store.insert(
        "turns", session_id="peer", native_turn_id="p1", trigger_msg_ids="[]", state="running",
        started_at=time.time(),
    )  # fmt: skip
    before = set(fake.messages)
    await a.complete(completion("completed"))
    (diff,) = [p for p in new_posts(fake, before) if p.startswith("Changes: 1 file")]
    assert "Changes may also include work from ` other `, active in the same folder" in diff


async def test_a_reset_after_a_stop_note_is_in_the_store_too(actor):
    """#1442 item 7 (M4c): the real completion after a stop's note that waited clears the ids of
    the note's messages in the store as well as in memory: a kill before its first post, and
    the restart still posts the answer from its first part."""
    a, fake, backend = actor
    await started(a, fake, backend)
    refuse_first(a, "@**Tester|20** turn interrupted")
    await stop_note(a)
    assert len(json.loads(a.store.rows("turns")[0]["final_message_ids"])) == 4  # 3 parts, a diff
    a.status = AsyncMock(side_effect=asyncio.CancelledError)  # right after the reset
    with pytest.raises(asyncio.CancelledError):
        await a.complete(completion("completed"))
    await a.close()
    a = restarted(a, backend)
    before = set(fake.messages)
    try:
        await a.complete(a.completion)
        posted = new_posts(fake, before)
        assert posted[:3] == PARTS
        later(a, "completed", posted[3:])
    finally:
        await a.close()


async def test_the_note_that_no_diff_is_available_goes_out_once(actor):
    """#1442 item 7 (M8): the diff fails and its note is posted; Zulip refuses the ping. The
    retry posts the ping alone. The note's id isn't among `final_message_ids`, whose count
    keeps the diff itself from a second post: `diff_message:` alone does here."""
    a, fake, backend = actor
    await started(a, fake, backend)
    a.manager.diff.side_effect = RuntimeError("no diff")
    refuse_first(a, "@**Tester|20** turn")
    before = set(fake.messages)
    await a.complete(completion("completed"))
    assert a.store.rows("turns")[0]["state"] == "delivery_pending"
    await a.complete(a.completion)
    posted = [p for p in new_posts(fake, before) if p != a.note(PENDING)]
    none = a.note("No diff available for this turn.")
    assert posted == [*PARTS, none, "@**Tester|20** turn completed"]


# ------------------------------------------- the diff of a turn that lost its sign-in (#1442)


def line_only(a) -> str:
    """The login line where there is no answer: the bridge's note, without a mention."""
    return login_line(a, "claude").replace("@**Tester|20** ", "")


NONE = "No diff available for this turn."
REFUSED = "This turn's diff could not be posted."
NO_CHANGE = t.DiffResult(files_changed=0, insertions=0, deletions=0, stat="", patch="")


@pytest.mark.parametrize("text", ["an answer", None], ids=["answer", "no-answer"])
@pytest.mark.parametrize("diff", ["changed", "unchanged", "none", "fails"])
async def test_a_lost_sign_in_posts_the_diff_before_its_line(actor, text, diff):
    """#1442 item 9 (SPEC §4.6): the answer, the diff, then the `!login` line, which carries the
    mention only after an answer, as before. A turn that changed nothing posts nothing between,
    nor does one whose diff git can't give (`none`); one whose diff raises an error says that
    none is available. Each as any turn does. The diff can link its files (§10.7). Without an
    answer, the row's `final_message_ids` holds the line alone, which a fork's report links to."""
    a, fake, backend = actor
    await started(a, fake, backend)
    a.refserve_url, render, snapshots = "https://files.example.org", a.renderer.render_diff, []

    async def spy(diff, context):
        snapshots.append(context.snapshot)
        return await render(diff, context)

    a.renderer.render_diff = spy
    if diff == "fails":
        a.manager.diff.side_effect = RuntimeError("no diff")
    elif diff != "changed":
        a.manager.diff.return_value = NO_CHANGE if diff == "unchanged" else None
    if text is None:
        a.renderer.render_agent_text = AsyncMock(side_effect=lambda text, context: [text])
    before = set(fake.messages)
    await a.complete(auth_failed(text))
    posted = [p.split("\n")[0].split(" (")[0] for p in new_posts(fake, before)[:-1]]
    between = {"changed": ["Changes: 1 file"], "fails": [a.note(NONE).split(" (")[0]]}
    assert posted == [*(PARTS if text else []), *between.get(diff, [])]
    line = login_line(a, "claude") if text else line_only(a)
    assert new_posts(fake, before)[-1] == line
    assert len(snapshots) == (diff == "changed") and None not in snapshots
    turn = a.store.rows("turns")[0]
    assert a.turn is None and turn["state"] == "failed"
    if text is None:
        (mid,) = json.loads(turn["final_message_ids"])
        assert fake.messages[mid]["content"] == line


@pytest.mark.parametrize("text", ["an answer", None], ids=["answer", "no-answer"])
@pytest.mark.parametrize("at", ["the-diff", "the-line"])
@pytest.mark.parametrize("how", ["refused", "restart"])
async def test_a_retry_after_a_lost_sign_in_posts_what_is_left_in_order(actor, text, at, how):
    """#1442 item 9: Zulip refuses the diff and the note in its place, or the line, and a retry
    follows; or the bridge is stopped before either post, and a restart follows. What was
    posted isn't posted again, and the diff never comes after the line."""
    a, fake, backend = actor
    await started(a, fake, backend)
    if text is None:
        a.renderer.render_agent_text = AsyncMock(side_effect=lambda text, context: [text])
    line = login_line(a, "claude") if text else line_only(a)
    targets = ("Changes: 1 file", a.note(REFUSED)) if at == "the-diff" else (line,)
    original = a.post

    async def post(content, *args):
        if content.startswith(targets):
            raise asyncio.CancelledError if how == "restart" else ZulipError("SERVER_ERROR", 502)
        return await original(content, *args)

    a.post = post
    before = set(fake.messages)
    if how == "restart":
        with pytest.raises(asyncio.CancelledError):
            await a.complete(auth_failed(text))
        await a.close()
        a = restarted(a, backend)
    else:
        await a.complete(auth_failed(text))
        assert a.store.rows("turns")[0]["state"] == "delivery_pending"
        a.post = original
    try:
        await a.complete(a.completion)
        posted = [p for p in new_posts(fake, before) if p != a.note(PENDING)]
        parts = PARTS if text else []
        assert posted[: len(parts)] == parts and posted[-1] == line
        (diff,) = posted[len(parts) : -1]
        assert diff.startswith("Changes: 1 file")
        assert a.turn is None and a.store.rows("turns")[0]["state"] == "failed"
    finally:
        await a.close()


@pytest.mark.parametrize("text", ["an answer", None], ids=["answer", "no-answer"])
async def test_a_line_an_earlier_release_posted_is_not_followed_by_a_diff(actor, text):
    """#1442 item 9: a release that posted no diff here was stopped between the line and the
    turn's settling. This one's start settles the turn, and posts nothing after the line."""
    a, fake, backend = actor
    await started(a, fake, backend)
    a.renderer.render_agent_text = AsyncMock(side_effect=lambda text, context: [text])
    a.completion = auth_failed(text)
    a.manager.diff.return_value = None  # that release's posts: no diff, and no record of one
    await a.publish_completion(a.completion)
    a.store.delete(f"diff_message:{a.turn['id']}")
    a.manager.diff.return_value = DIFF
    before = set(fake.messages)
    await a.complete(a.completion)
    assert new_posts(fake, before) == [] and a.turn is None


@pytest.mark.parametrize("case", ["line-kept", "answer-kept", "answer-kept-before-1442"])
async def test_the_diff_keeps_its_place_when_another_completion_takes_the_parts_up(actor, case):
    """#1442 item 9: recovery's summary and the turn's own completion differ, and Zulip refuses
    the summary's first post. The diff goes before the `!login` line kept as the one part, also
    when the turn's own completion, without an answer either, isn't a sign-in failure; and after
    an answer kept, also when that completion has no text, or when the row is one of a release
    before #1442, which kept `answered` false for it."""
    a, fake, backend = actor
    await started(a, fake, backend)
    if case == "line-kept":
        a.renderer.render_agent_text = AsyncMock(side_effect=lambda text, context: [text])
        summary, own = auth_failed(None), completion("failed", None)
    else:
        summary, own = completion("completed"), auth_failed(None)
    original = a.post

    async def post(content, *args):
        if content.startswith(("Changes: 1 file", a.note(REFUSED), PARTS[0])):
            raise ZulipError("SERVER_ERROR", 502)
        return await original(content, *args)

    a.post = post
    before = set(fake.messages)
    await a.complete(summary)
    a.post = original
    if case == "answer-kept-before-1442":
        key = f"answer_parts:{a.turn['id']}"
        a.store.set(key, {**a.store.get(key), "answered": False})
    await a.complete(own)
    posted = [p.split(" (+")[0] for p in new_posts(fake, before) if p != a.note(PENDING)]
    if case == "line-kept":
        assert posted == ["Changes: 1 file", line_only(a), "@**Tester|20** turn failed"]
    else:
        assert posted[:4] == [*PARTS, "Changes: 1 file"]
        assert case != "answer-kept" or posted[4:] == [login_line(a, "claude")]
    assert a.turn is None and a.store.rows("turns")[0]["state"] == "failed"


# ------------------------------------------------------------------- the turn's own sender


async def say(a, sender_id: int, name: str, text: str) -> int:
    mid = await a.poster.client.send(1, "topic", text)
    a.put(Delivery(mid, sender_id, name, text))
    await a.inbox.join()
    await asyncio.sleep(0)
    await a.inbox.join()
    return mid


@pytest.mark.parametrize("steer", [False, True], ids=["held", "steered"])
@pytest.mark.parametrize("end", ["auth-after-an-answer", "failed", "long"])
async def test_the_mentions_at_a_turns_end_name_its_sender(actor, steer, end):
    """#1385 item 2 (SPEC §4.8): Alice starts the turn; Bob, also allowed, writes during it,
    held with steering off, steered with it on, which makes him the session's latest sender.
    The login line, the `turn failed` ping and the long turn's mention go to Alice."""
    a, fake, backend = actor
    backend.kind = "claude"
    await say(a, 31, "Alice", "first")
    backend.capabilities = t.Capabilities(steer=steer, live_attach=True, rename=True)
    await say(a, 32, "Bob", "and this")
    assert a.row["last_sender_id"] == 32 and bool(a.store.held("s")) is not steer
    a.mention_after = 0 if end == "long" else 3600
    event = {
        "auth-after-an-answer": auth_failed("an answer"),
        "failed": completion("failed"),
        "long": completion("completed"),
    }[end]
    before = set(fake.messages)
    await a.complete(event, drain=False)
    mentions = [p for p in new_posts(fake, before) if "@**" in p]
    assert len(mentions) == 1 and "@**Alice|31**" in mentions[0], mentions


async def test_a_turn_of_an_earlier_release_mentions_the_latest_sender(actor):
    """A turn row without the name kept beside its `sender_id` (a release before #1385, or a
    terminal's turn): the session's latest sender, as before."""
    a, fake, _ = actor
    await send(a, fake, "first")
    a.store.delete(f"turn_sender:{a.turn['id']}")
    before = set(fake.messages)
    await a.complete(completion("failed"))
    assert new_posts(fake, before)[-1] == "@**Tester|20** turn failed"


@pytest.mark.parametrize("kept", [True, False], ids=["kept", "earlier-release"])
async def test_a_turn_before_a_held_command_mentions_its_own_sender(actor, kept):
    """Codex round 1 on #1425: at a reopen's catch-up, Alice's prompt, a command that waits for
    the session (`!model`), then Bob's prompt. The turn takes Alice's alone, and its row and its
    mentions name her, though Bob wrote last. A message held by a release before #1385, with
    no sender's id kept, names the session's latest sender, as before."""
    from zab.core.recovery import recover

    a, fake, backend = actor
    a.ready = False
    alice = await say(a, 31, "Alice", "first")
    if not kept:
        a.store.delete(f"held_sender:s:{alice}")
    mid = await a.poster.client.send(1, "topic", "!model other")
    a.put(("!model other", Delivery(mid, 31, "Alice", "!model other")))
    await a.inbox.join()
    await say(a, 32, "Bob", "second")
    assert a.row["last_sender_id"] == 32 and len(a.deferred) == 1
    backend.update_settings.side_effect = lambda sid, settings: settings
    info = t.SessionInfo(
        native_id="native", cwd=a.row["workspace"], settings=t.SessionSettings(), resume_hint="r"
    )
    await recover(a, info)
    await asyncio.sleep(0)
    await a.inbox.join()
    assert json.loads(a.turn["trigger_msg_ids"]) == [alice]
    assert [m["sender"] for m in a.store.held("s")] == ["Bob"]
    assert a.store.get(f"held_sender:s:{alice}") is None  # taken: forgotten
    before = set(fake.messages)
    await a.complete(completion("failed"), drain=False)
    who = "@**Alice|31**" if kept else "@**Bob|32**"
    assert new_posts(fake, before)[-1] == f"{who} turn failed"
    assert a.store.rows("turns")[0]["sender_id"] == (31 if kept else 32)


async def test_a_coalesced_turn_mentions_its_newest_messages_sender(actor):
    """#1442 item 7 (M2c): Alice's and Bob's messages, held during a turn, start the next one
    together. Its row and its mention name Bob, whose message is the newest (SPEC §4.8)."""
    a, fake, _ = actor
    await say(a, 20, "Tester", "first")
    await say(a, 31, "Alice", "second")
    await say(a, 32, "Bob", "third")
    await a.complete(completion("completed"))
    await asyncio.sleep(0)
    await a.inbox.join()
    assert len(json.loads(a.turn["trigger_msg_ids"])) == 2 and a.turn["sender_id"] == 32
    before = set(fake.messages)
    await a.complete(replace(completion("failed"), turn_id="turn2"))
    assert new_posts(fake, before)[-1] == "@**Bob|32** turn failed"


async def test_the_real_completion_after_a_settled_note_mentions_the_turns_sender(actor):
    """#1442 item 7 (M10b, M10): a stop's note settles Alice's turn, and Bob's message waits. The
    real completion's ping still names Alice: the note leaves the name kept with the turn,
    which goes as the real completion settles it."""
    a, fake, _ = actor
    await say(a, 31, "Alice", "first")
    turn_id = a.turn["id"]
    await say(a, 32, "Bob", "second")
    await stop_note(a)
    assert a.turn is None and a.store.get(f"turn_sender:{turn_id}") == "Alice"
    before = set(fake.messages)
    await a.complete(completion("failed"), drain=False)
    assert new_posts(fake, before)[-1] == "@**Alice|31** turn failed"
    assert a.store.get(f"turn_sender:{turn_id}") is None


# -------------------------------------------------------------- an answer of NULs and blanks


@pytest.mark.parametrize("text", ["\x00", "\x00\n", " \x00 \n"], ids=["nul", "nul-nl", "blanks"])
@pytest.mark.parametrize("kind", ["completed", "failed"])
async def test_an_answer_of_nuls_and_blanks_is_none(actor, kind, text):
    """#1385 item 3: Zulip refuses a blank message, as the fake does now, and the renderer drops
    NULs. Such a text is no answer: a completed turn gets "(no final message)", and a failure
    its note as with no text. A sign-in failure's line alone, without a mention:
    `test_session.py::test_auth_failure_posts_only_subscription_guidance`."""
    a, fake, backend = actor
    backend.kind = "claude"
    await send(a, fake, "first")
    before = set(fake.messages)
    await a.complete(completion(kind, text))
    posted = new_posts(fake, before)
    if kind == "failed":
        assert posted == [
            "(no final message)\n\n" + a.note("other: boom"),
            "@**Tester|20** turn failed",
        ]
    else:
        assert posted == ["(no final message)"]
    assert a.turn is None


async def test_the_fake_refuses_a_blank_message(actor):
    a, _, _ = actor
    for content in ("", " \n\t"):
        with pytest.raises(ZulipError) as refused:
            await a.poster.client.send(1, "topic", content)
        assert refused.value.code == "BAD_REQUEST"


# ------------------------------------------------ what #1636, #1647 and #1688 left (#1442, #1628)


@pytest.mark.parametrize("snapshot", ['{"ref":"start"}', None], ids=["git", "no-git-at-start"])
@pytest.mark.parametrize("kind", ["completed", "auth"])
async def test_a_refused_diff_says_so_and_where_the_changes_are(actor, kind, snapshot):
    """#1442 item 6: Zulip refuses the diff message. The line in its place no longer says that there
    is none: it names `!diff`, where that has a snapshot to compare with. The turn settles, and
    the diff isn't tried again."""
    a, fake, backend = actor
    await started(a, fake, backend)
    a.row["start_snapshot"] = snapshot
    refuse_first(a, "Changes: 1 file")
    before = set(fake.messages)
    await a.complete(completion(kind))
    says = REFUSED
    if snapshot:
        says += " !diff shows the changes since the session started."
    last = login_line(a, "claude") if kind == "auth" else "@**Tester|20** turn completed"
    assert new_posts(fake, before) == [*PARTS, a.note(says), last]
    assert a.turn is None and a.row["state"] == "idle"


@pytest.mark.parametrize("where", ["answer", "long-answer", "action", "kept"])
async def test_half_a_surrogate_pair_holds_no_answer_back(actor, monkeypatch, where):
    """#1628: half of a surrogate pair, which an agent's JSON can escape and no request to Zulip
    can carry, in the answer, in one long enough to be split, in an action that the turn's
    status shows, or in parts that an earlier release kept: the answer is posted at the first
    try, with U+FFFD in its place. The delivery failed at each, and the topic never got it. A
    fork's report has it so too: no prompt of its parent's can carry the half either."""
    from zab.core import fork

    a, fake, backend = actor
    monkeypatch.setattr(fork, "report_fork", report := AsyncMock())
    a.row["parent_session_id"] = "parent"
    await started(a, fake, backend)
    text, posts = "half \ud83d of it", ["half \ufffd of it"]
    a.renderer = MarkdownRenderer()
    if where == "long-answer":
        text = "half \ud83d of it\n" + "a line of it\n" * 1000
    elif where == "action":
        text, posts = "an answer", ["an answer"]
        a.actions["1"] = t.ItemInfo(
            item_id="1", kind=t.ItemKind.COMMAND, status="completed", title="echo \ud83d"
        )
    elif where == "kept":
        refuse_first(a, posts[0][:5])
        await a.complete(completion("completed", text))
        key = f"answer_parts:{a.turn['id']}"
        a.store.set(key, a.store.get(key) | {"parts": [text]})
    before = set(fake.messages)
    await a.complete(completion("completed", text))
    posted = new_posts(fake, before)
    if where == "long-answer":
        posts = [p for p in posted if "a line of it" in p]
        assert len(posts) == 2 and posts[0].startswith("half \ufffd of it\n")
    assert posted[:-2] == posts and posted[-1] == "@**Tester|20** turn completed"
    assert a.turn is None and a.row["state"] == "idle"
    # `ascii`: a failure that prints half a pair ends an xdist worker, no test named
    reported = ascii(report.await_args.args[1].final_text)
    assert reported == ascii(text.replace("\ud83d", "\ufffd"))


async def test_a_sign_in_failure_whose_line_does_not_render_still_posts_it(actor):
    """7977804240 on #1442, N1: without an answer, the `!login` line is the one part. Its render
    fails, and the line follows the message that stands for it, after the diff."""
    a, fake, backend = actor
    await started(a, fake, backend)
    a.renderer.render_agent_text.side_effect = RuntimeError("render failure")
    before = set(fake.messages)
    await a.complete(auth_failed(None))
    fallback, diff, line = new_posts(fake, before)
    assert fallback == a.note("Unable to format this answer. View it in the terminal.")
    assert diff.startswith("Changes: 1 file") and line == login_line(a, "claude")
    assert a.turn is None


async def test_an_answer_of_blanks_is_not_taken_for_the_login_line(actor):
    """7977804240 on #1442, N1: a snapshot's answer renders to blanks, and Zulip refuses the
    "(no final message)" in its place. The turn's own completion is a sign-in failure without
    an answer: it takes that part up, and the `!login` line follows it."""
    a, fake, backend = actor
    await started(a, fake, backend)
    a.renderer.render_agent_text = AsyncMock(
        side_effect=lambda text, context: [] if text == "<!-- -->" else [text]
    )
    refuse_first(a, "(no final message)")
    await a.complete(completion("completed", "<!-- -->"))
    before = set(fake.messages)
    await a.complete(auth_failed(None))
    none, diff, line = new_posts(fake, before)
    assert none == "(no final message)" and diff.startswith("Changes: 1 file")
    assert line == login_line(a, "claude") and a.turn is None


async def test_a_turn_taken_up_after_a_stops_note_keeps_its_own_end(actor):
    """7977804240 on #1442, N1: a stop's note settles a turn after 30 s. Its real completion comes
    two minutes later, and the bridge is killed before anything of it is posted: the restart
    shows the turn's own duration, not the note's."""
    import time

    a, fake, backend = actor
    await send(a, fake, "first")
    now = time.time()
    a.turn["started_at"] = now - 155
    a.store.update("turns", {"id": a.turn["id"]}, started_at=now - 155)
    await stop_note(a)
    a.store.update("turns", {"id": a.unconfirmed_turn["id"]}, ended_at=now - 125)
    a.status = AsyncMock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        await a.complete(completion("completed"))
    await a.close()
    a = restarted(a, backend)
    try:
        assert " · 2m " in a.status_text()
    finally:
        await a.close()
