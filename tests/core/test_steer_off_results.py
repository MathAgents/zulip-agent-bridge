"""A Claude turn of several `result`s with steering off, end to end offline (#1271, SPEC §9.7):
`BotBridge` on the fake Zulip and Claude on `fake_claude.py`, with `test_fork.py`'s rig."""

from __future__ import annotations

import json

import pytest
from test_fork import make_rig, parent  # noqa: F401 - make_rig is the rig fixture

from claude_recordings import recording
from zab.backends import claude_stream as cs

pytestmark = pytest.mark.integration
RECORDING = recording("subagent_background_quick", "2.1.311")


async def test_with_steering_off_every_answer_of_a_turn_is_posted_in_order(make_rig, monkeypatch):  # noqa: F811
    """The 2.1.311 recording of a background sub-agent: the turn's answer, then the answer of
    the loop the sub-agent's notification started. With `steer = false` the core posted the
    first alone and dropped the second; now both are posted, in order, with the note that the
    sub-agent's own command was stopped at the end, as with steering on."""
    rig = await make_rig("claude", steer=False)
    assert not rig.backend.capabilities.steer
    await parent(rig)
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_FIXTURE", str(RECORDING))
    before = len(rig.posts("topic"))
    await rig.say("@**Test Bot** start a sub-agent in the background")
    turns = await rig.turns(2)
    assert turns[-1]["state"] == "completed"
    records = [json.loads(line) for line in RECORDING.read_text().splitlines()]
    texts = [
        r["data"]["result"]
        for r in records
        if r["kind"] == "stdout" and r["data"].get("type") == "result"
    ]
    assert len(texts) == 2
    posted = "\n".join(rig.posts("topic")[before:])
    # each answer's first sentence, which the renderer leaves as it is
    at = [posted.find(text.split(". ")[0]) for text in (*texts, cs.BACKGROUND_NOTE.split(";")[0])]
    assert -1 not in at and at == sorted(at), (at, posted)
