"""The status message names the model that answered a turn in place of its own (#1941, SPEC
§4.9): `BotBridge` on the fake Zulip, with each real backend on its fake."""

from __future__ import annotations

from test_fork import make_rig as make_rig  # the fixtures
from test_fork import parent

from claude_recordings import MODEL

OTHER = "claude-opus-4-8"
FLAGGED = "ZAB_FAKE_CLAUDE_FLAGGED"


def statuses(rig, topic="topic") -> list[str]:
    return [p for p in rig.posts(topic) if p.startswith("✅ **Done**")]


async def test_a_claude_turns_status_says_it(make_rig, monkeypatch):
    """In its first line, after the model it was asked of; the next turn's says nothing."""
    rig = await make_rig("claude")
    await parent(rig)
    monkeypatch.setenv(FLAGGED, f"{OTHER}:cyber")
    await rig.say("factor this")
    await rig.turns(2)
    monkeypatch.delenv(FLAGGED)
    await rig.say("and now?")
    await rig.turns(3)
    first, flagged, last = (status.split("\n")[0] for status in statuses(rig))
    moved = f"changed by Claude Code to ` {OTHER} ` (flagged by safeguards as ` cyber `)"
    assert f"` {MODEL} `, {moved} · effort" in flagged
    assert f"` {MODEL} `" in first and f"` {MODEL} `" in last
    assert sum("changed by" in post for post in rig.posts("topic")) == 1


async def test_a_codex_turns_status_says_it(make_rig):
    """Codex's `model/rerouted`; it sends the next turn to the topic's model again by itself."""
    rig = await make_rig("codex")
    rig.server.hold = True
    await rig.say("@**Test Bot** hello")
    await rig.held("hello")
    thread = rig.row()["native_id"]
    (turn,) = rig.store.rows("turns", session_id=rig.row()["id"])
    await rig.server._send(
        rig.server._note(
            "model/rerouted",
            threadId=thread,
            turnId=turn["native_turn_id"],
            fromModel="gpt-fake",
            toModel="gpt-older",
            reason="highRiskCyberActivity",
        )
    )
    await rig.server.finish(thread, "done")
    await rig.turns(1)
    assert "` gpt-fake `, changed by Codex to ` gpt-older ` · effort" in statuses(rig)[0]
