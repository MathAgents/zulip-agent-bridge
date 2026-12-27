"""The answer of a Codex turn that completed is posted though the bridge didn't hear it, or heard
the turn in part (#1799, SPEC §7.8.1): it came while the bridge was away, and the turn's end, which
carries it, after the bridge was back. The real `Runtime` on the fake Zulip and `FakeAppServer`,
held by what is sent and shown. What the end carries is in `tests/backends/test_codex_turn_end.py`.
"""

from __future__ import annotations

import pytest
from test_fork import OWNER
from test_fork import restarts as restarts
from test_lazy_reopen import recovered, thread, until_true

from zab.backends import codex
from zab.testing.fake_codex import RpcFailure

pytestmark = pytest.mark.integration
ANSWER, NONE = "THE ANSWER", "(no final message)"
BOOM = {"message": "boom", "codexErrorInfo": "other"}


def ends(rig, sid: str, status: str = "completed", text: str | None = None) -> list[dict]:
    """The thread's newest turn ends, after a last message `text` if given: what Codex sends."""
    turn = rig.server.threads[sid]["turns"][-1]
    turn["error"] = BOOM if status == "failed" else None
    return rig.server._completion(rig.server.threads[sid], turn, status, text)


async def told(rig, notes: list[dict]) -> None:
    for note in notes:
        await rig.server._send(note)


def says(rig, sid: str, text: str, phase: str = "final_answer") -> dict:
    """A message of the thread's newest turn, which goes on: what Codex sends."""
    turn = rig.server.threads[sid]["turns"][-1]
    said, _ = rig.server._completion(rig.server.threads[sid], turn, "inProgress", text)
    said["params"]["item"]["phase"] = phase  # the thread's own item, too
    return said


async def running(rig) -> str:
    """A topic with an answered turn, and one that runs: its thread."""
    await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await rig.turns(1)
    rig.server.hold = True
    rig.fake.post_as(OWNER, "@**Test Bot** a long proof", "topic")
    await until_true(lambda: state(rig) == "running")
    rig.server.hold = False
    return thread(rig, "topic")


def state(rig) -> str:
    return rig.store().rows("sessions", topic="topic")[0]["state"]


@pytest.mark.parametrize(
    "status, phase, shown",
    [
        ("completed", "final_answer", ANSWER),
        # these ends carry nothing, and nothing else is asked: the limit that SPEC §7.8.1 states
        ("completed", "commentary", NONE),
        ("interrupted", "final_answer", NONE),
        ("failed", "final_answer", NONE),
    ],
)
async def test_a_last_message_that_came_while_the_bridge_was_away(restarts, status, phase, shown):
    rig = await restarts("codex")
    sid = await running(rig)
    await rig.stop()
    says(rig, sid, ANSWER, phase)
    await recovered(await rig.start())
    assert state(rig) == "running"
    before = len(rig.posts("topic"))
    await told(rig, ends(rig, sid, status))
    await rig.turns(2)
    answer = rig.posts("topic")[before]
    assert answer.split("\n")[0] == shown and ("boom" in answer) == (status == "failed")
    assert rig.ended("topic")[1]["state"] == status and state(rig) == "idle"


@pytest.mark.parametrize("status, shown", [("completed", ANSWER), ("interrupted", "The lemma.")])
async def test_an_interim_message_gives_way_to_the_answer(restarts, monkeypatch, status, shown):
    """The connection ends after it, and the answer comes before the next one. A stopped turn's end
    carries none, and the last message that the bridge heard stays, as before."""
    monkeypatch.setattr(codex.random, "uniform", lambda low, high: 0.01)
    rig = await restarts("codex")
    sid = await running(rig)
    await told(rig, [says(rig, sid, "The lemma.", "commentary")])
    says(rig, sid, ANSWER)
    resumes = len(rig.server.requests("thread/resume"))
    await rig.server.socket.close()
    await until_true(lambda: len(rig.server.requests("thread/resume")) > resumes)
    await until_true(lambda: state(rig) == "running" and sid in rig.server.held)
    await told(rig, ends(rig, sid, status))
    await rig.turns(2)
    assert [p for p in rig.posts("topic") if p in (ANSWER, "The lemma.", NONE)] == [shown]


@pytest.mark.parametrize("refused", [False, True])
async def test_a_topic_that_still_needs_status_says_so_after_the_answer(
    restarts, monkeypatch, refused
):
    """The reopen's list of the turns fails, and the turn ends after it: its answer is posted, by a
    `!status` if Zulip refused it, and the topic, whose session isn't open, doesn't read idle. The
    message that waits, or that `!status`, names the way out, which works."""
    rig = await restarts("codex")
    sid = await running(rig)
    await rig.stop()
    says(rig, sid, ANSWER)
    real, down = rig.server._thread_turns_list, [True]

    async def listed(params):
        if down:
            raise RpcFailure(-32603, "the rollout can't be read")
        return await real(params)

    monkeypatch.setattr(rig.server, "_thread_turns_list", listed)
    await rig.start()
    await until_true(lambda: state(rig) == "error")
    if refused:
        rig.fake.post_failure = 502
        await told(rig, ends(rig, sid))
        await until_true(lambda: rig.store().rows("turns")[-1]["state"] == "delivery_pending")
        rig.fake.post_failure = None
        rig.fake.post_as(OWNER, "!status", "topic")
        await until_true(lambda: "session needs recovery; use !status" in rig.posts("topic")[-1])
        assert rig.posts("topic")[-2] == ANSWER and state(rig) == "error"
    else:
        await told(rig, ends(rig, sid))
        await rig.turns(2)
        assert rig.posts("topic")[-1] == ANSWER and state(rig) == "error"
    rig.fake.post_as(OWNER, "@**Test Bot** and then?", "topic")
    await until_true(lambda: rig.posts("topic")[-1].endswith("use !status to retry."))
    down.clear()
    rig.fake.post_as(OWNER, "!status", "topic")
    await rig.turns(3)
    await until_true(lambda: state(rig) == "idle")
    assert rig.posts("topic").count(ANSWER) == 1


async def test_a_terminals_turn_after_a_failed_reopen_leaves_the_topic_in_error(
    restarts, monkeypatch
):
    """The thread is subscribed though its open failed, so a terminal's turn is still shown; the
    next message says what the topic needs."""
    rig = await restarts("codex")
    await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await rig.turns(1)
    sid = thread(rig, "topic")
    await rig.stop()

    async def listed(params):
        raise RpcFailure(-32603, "the rollout can't be read")

    monkeypatch.setattr(rig.server, "_thread_turns_list", listed)
    await rig.start()
    await until_true(lambda: state(rig) == "error" and sid in rig.server.held)
    turn = {"id": "theirs", "status": "inProgress", "items": [], "started": 0}
    rig.server.threads[sid]["turns"].append(turn)
    started = rig.server._note("turn/started", threadId=sid, turn=rig.server._turn_json(turn))
    await told(rig, [started, *ends(rig, sid, "completed", "a terminal's answer")])
    await rig.turns(2)
    assert "a terminal's answer" in rig.posts("topic") and state(rig) == "error"
    rig.fake.post_as(OWNER, "@**Test Bot** and then?", "topic")
    await until_true(lambda: rig.posts("topic")[-1].endswith("use !status to retry."))


async def test_a_terminals_turn_that_a_status_finds_is_shown_as_running(restarts, monkeypatch):
    """It began while the bridge was away, and the open that would have told of it failed. The
    `!status` that opens the session takes it up, and the topic leaves `error` there and then."""
    rig = await restarts("codex")
    await rig.start()
    rig.fake.post_as(OWNER, "@**Test Bot** remember orchid", "topic")
    await rig.turns(1)
    sid = thread(rig, "topic")
    await rig.stop()
    turn = {"id": "theirs", "status": "inProgress", "items": [], "started": 0}
    rig.server.threads[sid]["turns"].append(turn)
    real, down = rig.server._thread_turns_list, [True]

    async def listed(params):
        if down:
            raise RpcFailure(-32603, "the rollout can't be read")
        return await real(params)

    monkeypatch.setattr(rig.server, "_thread_turns_list", listed)
    await rig.start()
    await until_true(lambda: state(rig) == "error")
    down.clear()
    rig.fake.post_as(OWNER, "!status", "topic")
    await until_true(lambda: "recovery attempted" in rig.posts("topic")[-1])
    assert rig.posts("topic")[-1].startswith("⏳ Running") and state(rig) == "running"
    await told(rig, ends(rig, sid, "completed", ANSWER))
    await rig.turns(2)
    assert rig.posts("topic")[-1] == ANSWER and state(rig) == "idle"


async def test_a_turn_that_ends_while_codex_is_down_leaves_no_error(restarts):
    """No open failed: the session waits for the backend, not in `error` (SPEC §7.8.1)."""
    rig = await restarts("codex")
    sid = await running(rig)
    actor = rig.runtime.bridges[0].actors[sid]
    actor.put(("!backend-down",))
    await told(rig, ends(rig, sid, "completed", ANSWER))
    await rig.turns(2)
    assert not actor.ready and state(rig) == "idle"
