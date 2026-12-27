"""The last message of a turn that the bridge may not have heard (#1799, SPEC §8.5): the end of a
turn that completed carries it. What a topic shows is in `tests/core/test_answer_kept.py`."""

from __future__ import annotations

from pathlib import Path

import pytest

from backends.test_codex_fork import spec, turn, until
from backends.test_codex_lazy_open import daemon as daemon  # the fixture
from zab.backends.codex_events import EventMapper
from zab.core import types as t
from zab.testing.fake_codex import FakeCodex

pytestmark = pytest.mark.contract
RECORDED = Path(__file__).resolve().parents[2] / "tests/fixtures/codex/0.157.1"


def notifications(fixture: str) -> list[dict]:
    rows = [row for row in FakeCodex(RECORDED / fixture).records if "message" in row]
    received = [row["message"] for row in rows if row["direction"] == "receive"]
    return [m for m in received if "method" in m and "id" not in m]


@pytest.mark.parametrize(
    "fixture, carried",
    [(f"{name}.jsonl", True) for name in ("approval", "resume", "simple", "steer", "tool_use")]
    + [("interrupt.jsonl", False)],
)
def test_the_end_of_a_recorded_turn_carries_its_answer(fixture, carried):
    """As the bridge heard it live, where the turn completed; none, where it was interrupted."""

    def end(messages) -> t.TurnCompleted:
        mapper = EventMapper()
        events = [e for m in messages for e in mapper.notification(m["method"], m["params"])]
        (done,) = [e for e in events if isinstance(e, t.TurnCompleted)]
        return done

    messages = notifications(fixture)
    alone = end([m for m in messages if m["method"] == "turn/completed"])
    assert alone.final_text == (end(messages).final_text if carried else None)
    assert bool(alone.final_text) == carried


def heard(mapper, text: str) -> None:
    item = {"id": text, "type": "agentMessage", "text": text}
    mapper.notification("item/completed", {"threadId": "s", "turnId": "t", "item": item})


def end(mapper, *carried: str) -> str | None:
    items = [{"id": "last", "type": "agentMessage", "text": text} for text in carried]
    turn = {"id": "t", "status": "completed" if carried else "interrupted", "items": items}
    (done,) = mapper.notification("turn/completed", {"threadId": "s", "turn": turn})
    return done.final_text


def test_the_ends_own_message_counts_only_after_a_gap():
    """The last message heard is the answer, as before, though the end names another: Codex's
    source leaves an interim message after the answer out of it. After a new connection a message
    from before it may not be the last, and gives way to the end's, where that has one."""
    mapper = EventMapper()
    heard(mapper, "answer")
    heard(mapper, "interim, after a steer")
    assert end(mapper, "answer") == "interim, after a steer"
    heard(mapper, "interim")
    mapper.reconnected()
    assert end(mapper, "answer") == "answer"
    heard(mapper, "interim")
    mapper.reconnected()
    assert end(mapper) == "interim"  # a turn that was stopped: the last that is known
    mapper.reconnected()
    heard(mapper, "since")
    assert end(mapper, "another") == "since"


async def test_what_was_heard_before_the_thread_was_left_gives_way_too(daemon):
    """`_leave`: a mark that couldn't be read once, and the open after it, with the turn running."""
    fake, connect = daemon
    backend = await connect()
    sid = (await backend.create_session(spec("/w/x", "topic"))).native_id
    await turn(backend, sid, "hi")
    fake.hold = True
    await turn(backend, sid, "a long proof", wait=False)
    thread = fake.threads[sid]
    ran = thread["turns"][-1]
    await fake._send(fake._completion(thread, ran, "inProgress", "interim")[0])
    await until(backend, t.ItemCompleted, sid)
    await backend._leave(sid)
    fake._completion(thread, ran, "inProgress", "THE ANSWER")  # unheard
    await backend.open_session(sid, spec("/w/x", "topic"))
    await fake._send(fake._completion(thread, ran, "completed", None)[-1])
    assert (await until(backend, t.TurnCompleted, sid)).final_text == "THE ANSWER"
