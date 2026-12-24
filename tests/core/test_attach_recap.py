"""`!attach ID` shows a person's last message, never Claude Code's own record of a notification
(#1772, SPEC §9.8), end to end: `BotBridge` on the fake Zulip and the real Claude backend."""

from __future__ import annotations

import json

import pytest
from test_fork import make_rig as make_rig  # the fixture
from test_fork import parent

from zab.backends import claude as cb

pytestmark = pytest.mark.integration

NOTE = (
    "<task-notification>\n<task-id>a1</task-id>\n"
    "<output-file>/tmp/x/tasks/a1.output</output-file>\n</task-notification>"
)


def write(path: str, mode: str, records: list[dict]) -> None:
    with open(path, mode, encoding="utf-8") as f:
        f.writelines(json.dumps(record) + "\n" for record in records)


async def test_an_attached_sessions_recap_shows_what_the_person_wrote(make_rig):
    """The session's last loop was started by a notification. With no message of a person's, the
    recap says what it said without a `user` record. One run of the fake CLI makes the session."""
    rig = await make_rig("claude")
    row = await parent(rig)
    path = cb.find_transcript(str(rig.tmp / "account"), row["native_id"], row["workspace"])
    system = {"promptSource": "system", "origin": {"kind": "task-notification"}}
    note = {"type": "user", **system, "message": {"role": "user", "content": NOTE}}
    done = [{"type": "text", "text": "It finished."}]
    tail = [note, {"type": "assistant", "message": {"content": done}}]
    write(path, "a", tail)
    await rig.say("!detach")

    async def recap(topic: str) -> str:
        await rig.say(f"@**Test Bot** !attach {row['native_id']}", topic)
        found = [p for p in rig.posts(topic) if p.startswith("**Attached session**")]
        await rig.say("!detach", topic)
        return "\n".join(found)

    shown = await recap("two")
    said = shown.split("\n\nLast answer:\n")[0]
    assert said.startswith("**Attached session**\nLast user message:\n")
    assert said.endswith("remember orchid") and "task-notification" not in shown

    write(path, "w", [{**record, "cwd": row["workspace"]} for record in tail])
    assert (await recap("three")).startswith(
        "**Attached session**\nLast user message:\n(unavailable)\n\nLast answer:\n"
    )
