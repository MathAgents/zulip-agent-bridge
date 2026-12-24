"""What a failed turn tells the participant (#1565; SPEC §7.9): the words per kind of error, both
agents, with and without a message, through `completion_text`; then through `BotBridge` on the
fake Zulip, with Claude on `fake_claude.py` and Codex on `FakeAppServer` (`test_fork.py`'s rig).
"""

from __future__ import annotations

import json

import pytest
from test_fork import make_rig, parent  # noqa: F401 - make_rig is the rig fixture
from test_session import actor as actor

from claude_recordings import recording
from zab.core import presentation as view
from zab.core import types as t
from zab.core.commands import login_required
from zab.testing import fake_claude as fc

pytestmark = pytest.mark.integration
KINDS = ("claude", "codex")
#: The advice, word for word: what participants read, and what SPEC §7.9's table quotes
USAGE = (
    "Usage limit reached. Send your message again once the limit resets or is raised. If it "
    "applies to one model only, another may work (!model). !usage shows the limits the agent "
    "reports."
)
CONTEXT = (
    "The conversation doesn't fit in the model's context window. Start a new topic; if the agent "
    "still answers here, send !handover first, to have it write down where the work stands."
)
NETWORK = (
    "This looks like a network error, or an error at the model's service. Send your message again "
    "in a minute."
)
ADVISED = {"usage_limit": USAGE, "context_window": CONTEXT, "network": NETWORK}


@pytest.mark.parametrize("agent", KINDS)
def test_the_words_of_each_kind(actor, agent):
    """Every kind of the contract, so that a new one is decided here. A message that is zab's own
    ("Codex turn failed") reads as the error, never as what the agent said. A reset time is never
    shown, from either of its sources: `retry_after_s` changes nothing."""
    a, _fake, backend = actor
    backend.kind = agent
    note = f"⚠️ **Bridge** (not {agent.capitalize()}): "
    for kind in t.ErrorKind:
        for message in ("boom", "Codex turn failed", "", " \n"):
            error = t.ErrorInfo(kind=kind, message=message, retry_after_s=3600.0)
            event = t.TurnCompleted(
                session_id="native", turn_id="t1", status=t.TurnStatus.FAILED, error=error
            )
            if kind in ADVISED:
                shown = f" The error: {message}" if message.strip() else ""
                said = ADVISED[kind] + shown
            else:  # as before #1565, but that a blank message is said to be none
                shown = message if message.strip() else "(no message)"
                said = {
                    t.ErrorKind.AUTH: login_required(agent),
                    t.ErrorKind.BACKEND_UNAVAILABLE: message,
                    t.ErrorKind.SANDBOX: f"sandbox: {shown}",
                    t.ErrorKind.OTHER: f"other: {shown}",
                }[kind]
            bare = kind in (t.ErrorKind.AUTH, t.ErrorKind.BACKEND_UNAVAILABLE)
            none = "" if bare else "(no final message)\n\n"
            assert a.completion_text(event, None) == none + note + said
            if kind is not t.ErrorKind.AUTH:  # whose line is a message of its own (§4.6)
                assert a.completion_text(event, "Half.") == f"Half.\n\n{note}{said}"


@pytest.mark.parametrize("agent", KINDS)
def test_a_side_questions_refusal_has_the_same_words(agent):
    name = agent.capitalize()
    for kind, advice in ADVISED.items():
        said = view.side_failure(agent, kind, "x" * 300)
        assert said == f"{name} couldn't answer. {advice} The error: {'x' * 300}"
        assert len(said) < 800  # `btw.answer`'s cut
    assert view.side_failure(agent, "other", "boom") == f"{name} couldn't answer (other): boom"
    assert (
        view.side_failure(agent, "failed", "failed") == f"{name} couldn't answer (failed): failed"
    )


#: A failure of each advised kind in each backend's shape: Claude's API-error code and text (a
#: spend limit is known by its code alone), Codex's `codexErrorInfo` and message; Codex's last is
#: an answer whose stream stayed cut, as 0.177.3 reports it (`test_codex_error_codes.py`'s `CUT`)
FAILURES = {
    "claude": [
        (USAGE, "rate_limit", "You've hit your monthly spend limit."),
        (CONTEXT, "invalid_request", "Prompt is too long"),
        (NETWORK, "server_error", "API Error: Repeated 529 Overloaded errors."),
    ],
    "codex": [
        (USAGE, "apiKeySpendLimitExceeded", "The API key's spend limit was reached."),
        (CONTEXT, "contextWindowExceeded", "The context window is full."),
        (NETWORK, "serverOverloaded", "The server is overloaded."),
        (
            NETWORK,
            "other",
            "stream disconnected before completion: stream closed before response.completed",
        ),
    ],
}


@pytest.mark.parametrize("agent", KINDS)
async def test_a_failed_turn_and_a_failed_side_question_say_what_to_do(
    make_rig,  # noqa: F811
    monkeypatch,
    tmp_path,
    agent,
):
    """One rig per agent (a turn each is what it takes): its failures in turn, then, for
    Claude, a side question that fails the same way; Codex's is `test_codex_btw.py`'s."""
    rig = await make_rig(agent)
    await parent(rig)
    records = [json.loads(line) for line in recording("error").read_text().splitlines()]
    init = next(i for i, r in enumerate(records) if (r.get("data") or {}).get("subtype") == "init")
    for n, (advice, code, text) in enumerate(FAILURES[agent], start=2):
        if agent == "claude":
            tail = fc.error_records(records[init]["t"], text, error=code)
            fixture = tmp_path / f"{n}.jsonl"
            lines = [json.dumps(r) + "\n" for r in [*records[: init + 1], *tail]]
            fixture.write_text("".join(lines))
            monkeypatch.setenv("ZAB_FAKE_CLAUDE_FIXTURE", str(fixture))
            monkeypatch.setenv("ZAB_FAKE_CLAUDE_SIDE_FIXTURE", str(fixture))
            await rig.say(f"@**Test Bot** go {n}")
        else:
            rig.hold(True, monkeypatch)
            await rig.say(f"@**Test Bot** go {n}")
            await rig.held(f"go {n}")
            error = {"message": text, "codexErrorInfo": code}
            await rig.server.fail(rig.row()["native_id"], error)
        turn = (await rig.turns(n))[-1]
        assert turn["state"] == "failed"
        (final,) = json.loads(turn["final_message_ids"])
        note = rig.bridge.note(f"{advice} The error: {text}")
        assert rig.fake.messages[final]["content"] == f"(no final message)\n\n{note}"
        if agent == "claude":
            await rig.say(f"!btw why {n}?")
            refusal = rig.bridge.note(f"Claude couldn't answer. {advice} The error: {text}")
            await rig.until(lambda said=refusal: rig.posts("topic")[-1] == said, "the refusal")
