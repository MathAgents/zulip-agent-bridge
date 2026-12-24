"""SPEC §7.6 (#1520): `never` is the one approval policy the bridge sends Codex, wherever it sends
one, and a session set to another is refused, never run without asking. The backend, against the
scripted app-server; what a topic shows is in `tests/core/test_codex_never_topic.py`."""

import json

import pytest

from backends.test_codex_fork import codex as codex
from backends.test_codex_fork import spec, turn
from zab.core import types as t

pytestmark = pytest.mark.contract
#: What a config, `!new --approval` or a stored session can hold beside `never`: Codex's other
#: policies, `""` or nothing (Codex's own setting holds), and a value Codex doesn't know.
OTHERS = ["on-request", "untrusted", "bypassPermissions", None]


def said(value) -> str:
    return f"` {value} `" if value else "none (Codex's own setting holds)"


@pytest.mark.parametrize("value", OTHERS)
async def test_a_new_session_that_would_ask_is_refused_before_any_thread(codex, value):
    fake, backend = codex
    with pytest.raises(ValueError) as refused:
        await backend.create_session(spec("/w/p", "topic", approval=value))
    assert str(refused.value) == (
        f"This session's approval policy is {said(value)}, but zab no longer lets Codex ask you "
        "before it runs commands: the policy has to be `never`. So the bridge started nothing. "
        "Mention me with `!new --approval never` and your message: that starts a session in which "
        "Codex runs commands without asking you. If you didn't choose the policy with "
        "`--approval`, this agent's config does: whoever set it up can write "
        '`approval = "never"` there.'
    )
    assert not fake.requests("thread/start")


@pytest.mark.parametrize(
    "stored,reported,runs",
    [
        ("never", "on-request", True),  # another client's change of the thread's policy
        ("on-request", "never", False),
        ("untrusted", "never", False),
        ("bypassPermissions", "never", False),
        (None, "never", False),  # `""`: whatever Codex reports, which another client can change
        (None, "on-request", False),
    ],
)
async def test_a_stored_session_that_would_ask_opens_and_runs_nothing(
    codex, stored, reported, runs
):
    """After the upgrade: the session opens, so that `!status`, `!stop` and `!detach` go on
    working, and its turn, or a fork of it, is refused unless its policy is `never`."""
    fake, backend = codex
    sid = (await backend.create_session(spec("/w/p", "topic"))).native_id
    await turn(backend, sid, "first")
    fake.threads[sid]["approval"] = reported
    info = await backend.open_session(sid, spec("/w/p", "topic", approval=stored))
    assert info.native_id == sid
    before = json.dumps(fake.threads[sid], sort_keys=True)
    if runs:
        await turn(backend, sid, "second")
        assert fake.requests("turn/start")[-1]["approvalPolicy"] == "never"
        await backend.fork_session(sid, spec("/w/f", "fork", approval=None))
        assert fake.requests("thread/fork")[0]["approvalPolicy"] == "never"
        return
    asks = (
        "This session's approval policy is "
        f"{said(stored)}, but zab no longer lets "
        "Codex ask you before it runs commands: the policy has to be `never`. So the bridge "
    )
    way_on = "that starts a session in which Codex runs commands without asking you."
    with pytest.raises(t.SessionRefused) as refused:
        await backend.start_turn(sid, t.UserInput(text="second", client_id="c2"))
    assert str(refused.value) == (
        f"{asks}ran nothing, and Codex didn't get your message. Mention me with "
        "`!new --approval never` and the message in a new topic, or here after `!detach`: "
        f"{way_on} `!session` shows how to go on with this one in a terminal."
    )
    with pytest.raises(ValueError) as refused:
        await backend.fork_session(sid, spec("/w/f", "fork", approval=None))
    assert str(refused.value) == (
        f"{asks}made no fork. Mention me with `!new --approval never` in a new topic: {way_on}"
    )
    assert json.dumps(fake.threads[sid], sort_keys=True) == before
    assert len(fake.requests("turn/start")) == 1 and not fake.requests("thread/fork")
    assert await backend.side_question(sid, "why?", timeout_s=10)  # `!btw`: `never`, read-only
    assert fake.requests("turn/start")[-1]["approvalPolicy"] == "never"


@pytest.mark.parametrize("stored,steers", [("never", True), ("on-request", False), (None, False)])
async def test_a_session_that_would_ask_steers_no_turn(codex, stored, steers):
    """Codex round 3 on #1727: the running turn may be a terminal's, at `never`, and would run
    the message's commands without asking. Rejected, the message is held for a turn of its own."""
    fake, backend = codex
    sid = (await backend.create_session(spec("/w/p", "topic"))).native_id
    fake.hold = True
    tid = await turn(backend, sid, "first", wait=False)
    await backend.open_session(sid, spec("/w/p", "topic", approval=stored))
    message = t.UserInput(text="second", client_id="c2")
    if steers:
        await backend.steer(sid, tid, message)
        assert len(fake.requests("turn/steer")) == 1
        return
    with pytest.raises(t.SteerRejected):
        await backend.steer(sid, tid, message)
    assert not fake.requests("turn/steer")


async def test_a_pending_change_brings_back_no_older_policy(codex):
    """Codex round 4 on #1727: a change of effort that no turn has taken yet keeps the settings of
    when it was made. The session is judged by its stored policy, whatever that change holds."""
    fake, backend = codex
    sid = (await backend.create_session(spec("/w/p", "topic"))).native_id
    fake.hold = True
    tid = await turn(backend, sid, "first", wait=False)
    await backend.update_settings(sid, t.SessionSettings(approval="never", effort="high"))
    await backend.open_session(sid, spec("/w/p", "topic", approval="on-request"))
    assert backend.effective_settings(sid).approval == "never"  # the pending change's
    message = t.UserInput(text="second", client_id="c2")
    with pytest.raises(t.SteerRejected):
        await backend.steer(sid, tid, message)
    await fake.finish(sid, "done")
    with pytest.raises(t.SessionRefused):
        await backend.start_turn(sid, message)
    for given in (None, "never"):  # the child's own policy doesn't stand in for the parent's
        with pytest.raises(ValueError):
            await backend.fork_session(sid, spec("/w/f", "fork", approval=given))
    assert len(fake.requests("turn/start")) == 1
    assert not fake.requests("turn/steer") and not fake.requests("thread/fork")
